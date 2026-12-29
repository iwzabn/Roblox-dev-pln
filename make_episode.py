import argparse
import asyncio
import base64
import functools
import http.server
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# ---------- CONFIG ----------
W, H = 1280, 720
SR = 44100
GAP_SEC = 0.35           # short natural pause after every line
EDGE_TIMEOUT_SEC = 30.0  # stop a single stalled TTS request from hanging the runner

BASE_DIR = Path(__file__).parent.resolve()
BUILD_DIR = BASE_DIR / "build"
OUT_DIR = BASE_DIR / "output"

# Speaker colors + default voices (edge-tts with fallbacks, and Kokoro)
CAST_STYLE = {
    "MIA": {
        "tag_color": (255, 118, 138),
        "shirt": (92, 130, 214),
        "pants": (54, 62, 82),
        "shoes": (235, 238, 244),
        "hair": (68, 44, 34),
        "accent": (255, 118, 138),
        "skin": (244, 206, 178),
        "edge_voice": "en-US-AriaNeural",
        "edge_voices": [
            "en-US-AriaNeural",
            "en-US-JennyNeural",
            "en-US-AvaNeural",
            "en-GB-SoniaNeural",
            "en-AU-NatashaNeural",
        ],
        "kokoro_voice": "af_heart",
    },
    "LEO": {
        "tag_color": (86, 198, 160),
        "shirt": (214, 118, 72),
        "pants": (48, 56, 70),
        "shoes": (46, 52, 62),
        "hair": (38, 34, 42),
        "accent": (86, 198, 160),
        "skin": (222, 178, 144),
        "edge_voice": "en-US-GuyNeural",
        "edge_voices": [
            "en-US-GuyNeural",
            "en-US-ChristopherNeural",
            "en-US-AndrewNeural",
            "en-GB-RyanNeural",
            "en-AU-WilliamNeural",
        ],
        "kokoro_voice": "am_fenrir",
    },
    "NARRATOR": {
        "tag_color": (250, 204, 92),
        "shirt": (120, 120, 130),
        "pants": (52, 56, 66),
        "shoes": (40, 44, 52),
        "hair": (60, 60, 60),
        "accent": (250, 204, 92),
        "skin": (235, 205, 180),
        "edge_voice": "en-US-AndrewNeural",
        "edge_voices": [
            "en-US-AndrewNeural",
            "en-US-ChristopherNeural",
            "en-US-EricNeural",
            "en-US-GuyNeural",
            "en-GB-RyanNeural",
        ],
        "kokoro_voice": "bm_george",
    },
}

# ---------- EMBEDDED THREE.JS r188 3D SCENE ENGINE ----------
SCENE_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <style>
    html, body { margin: 0; padding: 0; overflow: hidden; background: #1c222d; }
    canvas { display: block; }
  </style>
  <script type="importmap">
    {
      "imports": {
        "three": "https://cdn.jsdelivr.net/npm/three@0.188.0/build/three.module.js",
        "three/addons/": "https://cdn.jsdelivr.net/npm/three@0.188.0/examples/jsm/"
      }
    }
  </script>
</head>
<body>
  <canvas id="c"></canvas>
  <script type="module">
    import * as THREE from "three";

    function rgbHex(arr) {
      return (arr[0] << 16) | (arr[1] << 8) | arr[2];
    }

    function makeCanvasTexture(w, h, drawFn, repeatX = 1, repeatY = 1) {
      const cvs = document.createElement("canvas");
      cvs.width = w;
      cvs.height = h;
      const ctx = cvs.getContext("2d");
      drawFn(ctx, w, h);
      const tex = new THREE.CanvasTexture(cvs);
      tex.colorSpace = THREE.SRGBColorSpace;
      if (repeatX !== 1 || repeatY !== 1) {
        tex.wrapS = THREE.RepeatWrapping;
        tex.wrapT = THREE.RepeatWrapping;
        tex.repeat.set(repeatX, repeatY);
      }
      return tex;
    }

    function boxMesh(w, h, d, mat, x, y, z, cast = true, recv = true) {
      const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat);
      m.position.set(x, y, z);
      m.castShadow = cast;
      m.receiveShadow = recv;
      return m;
    }

    function buildDeskUnit(x, z, accentHex = 0x5c82d6, withNotebook = true) {
      const g = new THREE.Group();
      const woodTop = new THREE.MeshLambertMaterial({ color: 0xc89258 });
      const woodFront = new THREE.MeshLambertMaterial({ color: 0xaa7440 });
      const metal = new THREE.MeshPhongMaterial({ color: 0x454c58, shininess: 35 });

      // Chair positioned slightly behind desk
      const chairSeat = new THREE.MeshLambertMaterial({ color: 0x546880 });
      g.add(boxMesh(0.78, 0.08, 0.72, chairSeat, 0, 0.50, -0.76, true, true));
      g.add(boxMesh(0.76, 0.62, 0.08, chairSeat, 0, 0.84, -1.09, true, true));
      for (const lx of [-0.32, 0.32]) {
        for (const lz of [-1.04, -0.48]) {
          g.add(boxMesh(0.06, 0.50, 0.06, metal, lx, 0.25, lz, true, false));
        }
      }

      // Desk top + front modesty panel (naturally occludes seated laps in 3D)
      g.add(boxMesh(1.70, 0.07, 0.72, woodTop, 0, 0.86, 0.0, true, true));
      g.add(boxMesh(1.58, 0.58, 0.06, woodFront, 0, 0.54, 0.30, true, true));
      for (const lx of [-0.76, 0.76]) {
        for (const lz of [-0.28, 0.28]) {
          g.add(boxMesh(0.07, 0.84, 0.07, metal, lx, 0.42, lz, true, false));
        }
      }

      if (withNotebook) {
        const nb = new THREE.Group();
        nb.add(boxMesh(0.46, 0.025, 0.34, new THREE.MeshLambertMaterial({ color: accentHex }), 0, 0.012, 0, true, true));
        nb.add(boxMesh(0.41, 0.022, 0.29, new THREE.MeshLambertMaterial({ color: 0xf7f5eb }), 0, 0.028, 0, false, true));
        nb.position.set(-0.32, 0.895, -0.02);
        nb.rotation.y = 0.14;
        g.add(nb);

        // Pencil
        const pencil = new THREE.Mesh(
          new THREE.CylinderGeometry(0.014, 0.014, 0.24, 8),
          new THREE.MeshLambertMaterial({ color: 0xf2c23a })
        );
        pencil.rotation.z = Math.PI / 2;
        pencil.rotation.y = 0.42;
        pencil.position.set(0.28, 0.908, -0.04);
        pencil.castShadow = true;
        g.add(pencil);

        // Small cup
        const cup = new THREE.Mesh(
          new THREE.CylinderGeometry(0.065, 0.055, 0.14, 12),
          new THREE.MeshPhongMaterial({ color: 0xeeeeee, shininess: 40 })
        );
        cup.position.set(0.56, 0.965, -0.10);
        cup.castShadow = true;
        g.add(cup);
      }

      g.position.set(x, 0, z);
      return g;
    }

    function createClassroom() {
      const group = new THREE.Group();

      // Wood plank floor texture
      const floorTex = makeCanvasTexture(512, 512, (ctx, w, h) => {
        ctx.fillStyle = "#c9a678";
        ctx.fillRect(0, 0, w, h);
        const plankH = 64;
        for (let r = 0; r < h / plankH; r++) {
          ctx.fillStyle = r % 2 === 0 ? "#c8a373" : "#bf9868";
          ctx.fillRect(0, r * plankH, w, plankH - 2);
          ctx.fillStyle = "#9d784d";
          ctx.fillRect(0, r * plankH + plankH - 2, w, 2);
          const offset = (r % 2) * 128;
          for (let c = offset; c < w; c += 256) {
            ctx.fillRect(c, r * plankH, 2, plankH);
          }
        }
      }, 3, 2);
      const floor = new THREE.Mesh(
        new THREE.PlaneGeometry(16, 12),
        new THREE.MeshLambertMaterial({ map: floorTex })
      );
      floor.rotation.x = -Math.PI / 2;
      floor.position.set(0, 0, 0.2);
      floor.receiveShadow = true;
      group.add(floor);

      // Walls & baseboard
      const wallMat = new THREE.MeshLambertMaterial({ color: 0xede3cf });
      const sideWallMat = new THREE.MeshLambertMaterial({ color: 0xe2d6be });
      const trimMat = new THREE.MeshLambertMaterial({ color: 0xa4805a });
      const ceilMat = new THREE.MeshLambertMaterial({ color: 0xf4f0e6 });

      group.add(boxMesh(16, 5.0, 0.25, wallMat, 0, 2.5, -4.35, false, true));
      group.add(boxMesh(16, 0.28, 0.08, trimMat, 0, 0.14, -4.19, false, true));
      group.add(boxMesh(0.25, 5.0, 12, sideWallMat, -5.8, 2.5, 0.4, false, true));
      group.add(boxMesh(0.25, 5.0, 12, sideWallMat, 5.8, 2.5, 0.4, false, true));
      group.add(boxMesh(16, 0.2, 12, ceilMat, 0, 4.9, 0.4, false, false));

      // Ceiling light panels
      const lightPanelMat = new THREE.MeshBasicMaterial({ color: 0xfffce8 });
      for (const lx of [-2.4, 2.4]) {
        group.add(boxMesh(1.9, 0.06, 0.55, lightPanelMat, lx, 4.78, -0.8, false, false));
      }

      // Left sunlit windows
      const frameMat = new THREE.MeshLambertMaterial({ color: 0x8e7254 });
      const skyMat = new THREE.MeshBasicMaterial({ color: 0xaedcf8 });
      for (const wz of [-2.2, 0.35]) {
        group.add(boxMesh(0.14, 2.15, 1.65, frameMat, -5.64, 2.45, wz, false, false));
        group.add(boxMesh(0.06, 1.88, 1.38, skyMat, -5.56, 2.45, wz, false, false));
        group.add(boxMesh(0.09, 1.92, 0.07, frameMat, -5.54, 2.45, wz, false, false));
        group.add(boxMesh(0.09, 0.07, 1.44, frameMat, -5.54, 2.45, wz, false, false));
        group.add(boxMesh(0.26, 0.09, 1.80, frameMat, -5.52, 1.36, wz, true, true));
      }

      // Whiteboard on back wall
      const boardTex = makeCanvasTexture(1024, 420, (ctx, w, h) => {
        ctx.fillStyle = "#f9faf6";
        ctx.fillRect(0, 0, w, h);
        ctx.fillStyle = "#2b4257";
        ctx.font = "bold 72px sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("Welcome, Room 7!", w / 2, 165);
        ctx.fillStyle = "#3f7d6e";
        ctx.font = "bold 46px sans-serif";
        ctx.fillText("Be someone's good day.", w / 2, 245);
        ctx.fillStyle = "#f0be4d";
        ctx.fillRect(140, 305, 110, 82);
        ctx.fillStyle = "#95d3bd";
        ctx.fillRect(780, 295, 120, 76);
      });
      group.add(boxMesh(4.9, 2.08, 0.12, new THREE.MeshPhongMaterial({ color: 0x7c8a96, shininess: 25 }), 0, 2.25, -4.16, false, true));
      const boardFace = new THREE.Mesh(
        new THREE.PlaneGeometry(4.62, 1.84),
        new THREE.MeshLambertMaterial({ map: boardTex })
      );
      boardFace.position.set(0, 2.25, -4.09);
      boardFace.receiveShadow = true;
      group.add(boardFace);
      group.add(boxMesh(3.8, 0.08, 0.18, new THREE.MeshPhongMaterial({ color: 0x8e9aa6 }), 0, 1.24, -4.06, true, true));

      // Wall clock left of whiteboard
      const clockTex = makeCanvasTexture(256, 256, (ctx, w, h) => {
        ctx.fillStyle = "#fffdf8";
        ctx.beginPath(); ctx.arc(128, 128, 118, 0, Math.PI * 2); ctx.fill();
        ctx.strokeStyle = "#3c4654"; ctx.lineWidth = 14; ctx.stroke();
        ctx.fillStyle = "#2c3440";
        for (let i = 0; i < 12; i++) {
          const a = (i / 12) * Math.PI * 2;
          ctx.beginPath(); ctx.arc(128 + Math.sin(a) * 90, 128 - Math.cos(a) * 90, 6, 0, Math.PI * 2); ctx.fill();
        }
        ctx.strokeStyle = "#222933"; ctx.lineWidth = 10; ctx.lineCap = "round";
        ctx.beginPath(); ctx.moveTo(128, 128); ctx.lineTo(128, 66); ctx.stroke();
        ctx.lineWidth = 7;
        ctx.beginPath(); ctx.moveTo(128, 128); ctx.lineTo(182, 142); ctx.stroke();
      });
      const clock = new THREE.Mesh(
        new THREE.CircleGeometry(0.38, 24),
        new THREE.MeshLambertMaterial({ map: clockTex })
      );
      clock.position.set(-3.45, 3.25, -4.16);
      group.add(clock);

      // Cork bulletin board right of whiteboard
      group.add(boxMesh(2.05, 1.55, 0.10, new THREE.MeshLambertMaterial({ color: 0x7a5436 }), 3.85, 2.25, -4.16, false, true));
      group.add(boxMesh(1.86, 1.36, 0.06, new THREE.MeshLambertMaterial({ color: 0xc28f5c }), 3.85, 2.25, -4.12, false, true));
      group.add(boxMesh(0.55, 0.62, 0.02, new THREE.MeshLambertMaterial({ color: 0xf7e686 }), 3.45, 2.42, -4.08, false, true));
      group.add(boxMesh(0.62, 0.50, 0.02, new THREE.MeshLambertMaterial({ color: 0x9fdcc8 }), 4.22, 2.30, -4.08, false, true));
      group.add(boxMesh(0.68, 0.44, 0.02, new THREE.MeshLambertMaterial({ color: 0xf7b2ba }), 3.86, 1.88, -4.08, false, true));

      // Back row desks for depth
      group.add(buildDeskUnit(-2.6, -2.5, 0xd8b24c, false));
      group.add(buildDeskUnit(2.6, -2.5, 0x6ea998, false));

      // Front row desks for seated Mia & Leo (real 3D occlusion in front of seated characters)
      group.add(buildDeskUnit(-1.65, 0.72, 0x5c82d6, true));
      group.add(buildDeskUnit(1.65, 0.72, 0xd67648, true));

      // Lights
      const hemi = new THREE.HemisphereLight(0xf6f4ea, 0x8d7252, 0.95);
      group.add(hemi);

      const sun = new THREE.DirectionalLight(0xfff1d6, 1.35);
      sun.position.set(-5.2, 6.2, 4.8);
      sun.castShadow = true;
      sun.shadow.mapSize.set(1024, 1024);
      sun.shadow.camera.near = 1;
      sun.shadow.camera.far = 20;
      sun.shadow.camera.left = -6.5;
      sun.shadow.camera.right = 6.5;
      sun.shadow.camera.top = 5.5;
      sun.shadow.camera.bottom = -2.5;
      sun.shadow.bias = -0.0009;
      group.add(sun);

      const fill = new THREE.DirectionalLight(0xb8d4f5, 0.48);
      fill.position.set(5.0, 3.2, 4.5);
      group.add(fill);

      return group;
    }

    function createHallway() {
      const group = new THREE.Group();

      // Checkered vinyl floor
      const tileTex = makeCanvasTexture(512, 512, (ctx, w, h) => {
        const s = 128;
        for (let y = 0; y < h; y += s) {
          for (let x = 0; x < w; x += s) {
            const alt = ((x / s) + (y / s)) % 2 === 0;
            ctx.fillStyle = alt ? "#bcc6d0" : "#a8b3be";
            ctx.fillRect(x, y, s, s);
          }
        }
      }, 4, 3);
      const floor = new THREE.Mesh(
        new THREE.PlaneGeometry(16, 12),
        new THREE.MeshLambertMaterial({ map: tileTex })
      );
      floor.rotation.x = -Math.PI / 2;
      floor.position.set(0, 0, 0.4);
      floor.receiveShadow = true;
      group.add(floor);

      // Walls
      const upperMat = new THREE.MeshLambertMaterial({ color: 0xe3e8ed });
      const lowerMat = new THREE.MeshLambertMaterial({ color: 0x7b95b0 });
      const trimMat = new THREE.MeshLambertMaterial({ color: 0x4b5c6e });
      const ceilMat = new THREE.MeshLambertMaterial({ color: 0xdfe4ea });

      group.add(boxMesh(16, 5.0, 0.25, upperMat, 0, 2.5, -3.95, false, true));
      group.add(boxMesh(16, 1.35, 0.06, lowerMat, 0, 0.675, -3.82, false, true));
      group.add(boxMesh(16, 0.10, 0.09, trimMat, 0, 1.36, -3.81, false, true));
      group.add(boxMesh(0.25, 5.0, 12, upperMat, -6.2, 2.5, 0.4, false, true));
      group.add(boxMesh(0.25, 5.0, 12, upperMat, 6.2, 2.5, 0.4, false, true));
      group.add(boxMesh(16, 0.2, 12, ceilMat, 0, 4.75, 0.4, false, false));

      // Ceiling lights
      const glowMat = new THREE.MeshBasicMaterial({ color: 0xfefce8 });
      for (const lx of [-2.8, 0, 2.8]) {
        group.add(boxMesh(1.5, 0.08, 0.55, glowMat, lx, 4.62, -1.2, false, false));
      }

      // Center double classroom door
      const doorFrame = new THREE.MeshLambertMaterial({ color: 0x524030 });
      const doorWood = new THREE.MeshLambertMaterial({ color: 0xb68a5e });
      const glassMat = new THREE.MeshPhongMaterial({ color: 0xaed4e8, shininess: 80 });
      const metalMat = new THREE.MeshPhongMaterial({ color: 0xc8ced6, shininess: 90 });

      group.add(boxMesh(2.45, 2.95, 0.14, doorFrame, 0, 1.475, -3.79, false, true));
      for (const side of [-1, 1]) {
        const dx = side * 0.55;
        group.add(boxMesh(1.06, 2.80, 0.10, doorWood, dx, 1.42, -3.74, true, true));
        group.add(boxMesh(0.62, 0.96, 0.04, glassMat, dx, 1.98, -3.68, false, false));
        group.add(boxMesh(0.76, 0.07, 0.08, metalMat, dx, 1.12, -3.66, false, false));
      }
      // Room 7 sign above door
      const signTex = makeCanvasTexture(512, 140, (ctx, w, h) => {
        ctx.fillStyle = "#2b425c";
        ctx.fillRect(0, 0, w, h);
        ctx.strokeStyle = "#f2c864";
        ctx.lineWidth = 10;
        ctx.strokeRect(8, 8, w - 16, h - 16);
        ctx.fillStyle = "#ffffff";
        ctx.font = "bold 74px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("ROOM 7", w / 2, h / 2 + 4);
      });
      const signMesh = new THREE.Mesh(
        new THREE.BoxGeometry(1.5, 0.42, 0.08),
        new THREE.MeshLambertMaterial({ map: signTex })
      );
      signMesh.position.set(0, 3.30, -3.72);
      group.add(signMesh);

      // Locker banks left & right
      const lockerBody = new THREE.MeshPhongMaterial({ color: 0x4b77a8, shininess: 30 });
      const lockerDoor = new THREE.MeshPhongMaterial({ color: 0x5d8bbf, shininess: 35 });
      const ventMat = new THREE.MeshLambertMaterial({ color: 0x2a4362 });
      const lockerXs = [-5.0, -4.15, -3.3, -2.45, 2.45, 3.3, 4.15, 5.0];
      for (const lx of lockerXs) {
        group.add(boxMesh(0.82, 2.65, 0.56, lockerBody, lx, 1.325, -3.52, true, true));
        group.add(boxMesh(0.74, 2.50, 0.04, lockerDoor, lx, 1.325, -3.22, false, true));
        for (const vy of [2.25, 2.13, 2.01]) {
          group.add(boxMesh(0.46, 0.05, 0.03, ventMat, lx, vy, -3.19, false, false));
        }
        group.add(boxMesh(0.06, 0.14, 0.06, metalMat, lx + 0.25, 1.32, -3.18, false, false));
      }

      // Lights
      group.add(new THREE.HemisphereLight(0xf0f4fa, 0x76808a, 1.0));
      const key = new THREE.DirectionalLight(0xfffaf0, 1.25);
      key.position.set(2.5, 6.2, 5.4);
      key.castShadow = true;
      key.shadow.mapSize.set(1024, 1024);
      key.shadow.camera.near = 1;
      key.shadow.camera.far = 20;
      key.shadow.camera.left = -6.5;
      key.shadow.camera.right = 6.5;
      key.shadow.camera.top = 5.5;
      key.shadow.camera.bottom = -2.5;
      key.shadow.bias = -0.0009;
      group.add(key);

      const rim = new THREE.DirectionalLight(0xaad0ff, 0.45);
      rim.position.set(-4.5, 3.0, 3.0);
      group.add(rim);

      return group;
    }

    function createCharacter(id, style) {
      const root = new THREE.Group();
      const skinMat = new THREE.MeshLambertMaterial({ color: rgbHex(style.skin) });
      const shirtMat = new THREE.MeshLambertMaterial({ color: rgbHex(style.shirt) });
      const hairMat = new THREE.MeshPhongMaterial({ color: rgbHex(style.hair), shininess: 22 });
      const pantsMat = new THREE.MeshLambertMaterial({ color: rgbHex(style.pants || [54, 62, 82]) });
      const shoeMat = new THREE.MeshPhongMaterial({ color: rgbHex(style.shoes || [232, 236, 244]), shininess: 25 });
      const accentMat = new THREE.MeshPhongMaterial({ color: rgbHex(style.accent || style.tag_color), shininess: 35 });

      // Hip / body pivot at y=0.68 so standing feet sit exactly on y=0.0
      const hipPivot = new THREE.Group();
      hipPivot.position.set(0, 0.68, 0);
      root.add(hipPivot);

      // Legs (hip -> thigh -> knee -> shin -> shoe)
      function makeLeg(sideX) {
        const legPivot = new THREE.Group();
        legPivot.position.set(sideX, 0, 0);
        const thigh = new THREE.Mesh(new THREE.CapsuleGeometry(0.105, 0.17, 6, 12), pantsMat);
        thigh.position.set(0, -0.17, 0);
        thigh.castShadow = true;
        thigh.receiveShadow = true;
        legPivot.add(thigh);

        const kneePivot = new THREE.Group();
        kneePivot.position.set(0, -0.34, 0);
        const shin = new THREE.Mesh(new THREE.CapsuleGeometry(0.095, 0.16, 6, 12), pantsMat);
        shin.position.set(0, -0.14, 0);
        shin.castShadow = true;
        shin.receiveShadow = true;
        kneePivot.add(shin);

        const shoe = new THREE.Mesh(new THREE.BoxGeometry(0.19, 0.11, 0.30), shoeMat);
        shoe.position.set(0, -0.285, 0.055);
        shoe.castShadow = true;
        shoe.receiveShadow = true;
        kneePivot.add(shoe);

        legPivot.add(kneePivot);
        return { legPivot, kneePivot };
      }
      const leftLeg = makeLeg(-0.135);
      const rightLeg = makeLeg(0.135);
      hipPivot.add(leftLeg.legPivot, rightLeg.legPivot);

      // Upper body / hoodie torso
      const bodyPivot = new THREE.Group();
      hipPivot.add(bodyPivot);

      const torso = new THREE.Mesh(new THREE.CapsuleGeometry(0.255, 0.34, 8, 16), shirtMat);
      torso.scale.set(1.06, 1.0, 0.84);
      torso.position.set(0, 0.31, 0);
      torso.castShadow = true;
      torso.receiveShadow = true;
      bodyPivot.add(torso);

      // Hoodie front pocket + collar + drawstrings
      const pocket = boxMesh(0.30, 0.16, 0.08, shirtMat, 0, 0.18, 0.19, false, true);
      bodyPivot.add(pocket);
      const collar = new THREE.Mesh(new THREE.TorusGeometry(0.15, 0.045, 8, 18), shirtMat);
      collar.rotation.x = Math.PI / 2;
      collar.position.set(0, 0.62, 0.01);
      bodyPivot.add(collar);
      const cordMat = new THREE.MeshLambertMaterial({ color: 0xf4f5f8 });
      for (const sx of [-0.055, 0.055]) {
        bodyPivot.add(boxMesh(0.022, 0.16, 0.022, cordMat, sx, 0.50, 0.215, false, false));
      }

      // Arms
      function makeArm(sideX) {
        const armPivot = new THREE.Group();
        armPivot.position.set(sideX, 0.55, 0);
        const sleeve = new THREE.Mesh(new THREE.CapsuleGeometry(0.082, 0.28, 6, 12), shirtMat);
        sleeve.position.set(0, -0.21, 0);
        sleeve.castShadow = true;
        armPivot.add(sleeve);
        const hand = new THREE.Mesh(new THREE.SphereGeometry(0.082, 12, 10), skinMat);
        hand.position.set(0, -0.42, 0);
        hand.castShadow = true;
        armPivot.add(hand);
        return armPivot;
      }
      const leftArm = makeArm(-0.335);
      const rightArm = makeArm(0.335);
      bodyPivot.add(leftArm, rightArm);

      // Neck & Head pivot
      const neck = new THREE.Mesh(new THREE.CylinderGeometry(0.085, 0.095, 0.16, 12), skinMat);
      neck.position.set(0, 0.66, 0);
      bodyPivot.add(neck);

      const headPivot = new THREE.Group();
      headPivot.position.set(0, 0.99, 0);
      bodyPivot.add(headPivot);

      const head = new THREE.Mesh(new THREE.SphereGeometry(0.315, 22, 18), skinMat);
      head.scale.set(1.0, 1.04, 0.96);
      head.castShadow = true;
      head.receiveShadow = true;
      headPivot.add(head);

      // Ears
      for (const sx of [-0.305, 0.305]) {
        const ear = new THREE.Mesh(new THREE.SphereGeometry(0.068, 10, 10), skinMat);
        ear.position.set(sx, -0.02, -0.01);
        headPivot.add(ear);
      }

      // Cute subtle nose
      const nose = new THREE.Mesh(new THREE.SphereGeometry(0.042, 10, 10), skinMat);
      nose.position.set(0, -0.02, 0.302);
      headPivot.add(nose);

      // Sculpted stylized hair
      const cap = new THREE.Mesh(
        new THREE.SphereGeometry(0.335, 22, 16, 0, Math.PI * 2, 0, Math.PI * 0.56),
        hairMat
      );
      cap.position.set(0, 0.03, -0.015);
      cap.rotation.x = -0.18;
      cap.castShadow = true;
      headPivot.add(cap);

      if (id === "MIA") {
        // Shoulder-length back hair + side curls + hair clip
        const backHair = new THREE.Mesh(new THREE.CapsuleGeometry(0.24, 0.28, 8, 16), hairMat);
        backHair.scale.set(1.36, 1.0, 0.72);
        backHair.position.set(0, -0.11, -0.14);
        backHair.castShadow = true;
        headPivot.add(backHair);

        for (const sx of [-0.24, 0.24]) {
          const lock = new THREE.Mesh(new THREE.CapsuleGeometry(0.10, 0.26, 6, 10), hairMat);
          lock.position.set(sx, -0.10, 0.02);
          lock.castShadow = true;
          headPivot.add(lock);
        }
        const bangs = new THREE.Mesh(new THREE.SphereGeometry(0.19, 14, 12), hairMat);
        bangs.scale.set(1.5, 0.45, 0.55);
        bangs.position.set(-0.04, 0.22, 0.20);
        bangs.rotation.z = -0.18;
        headPivot.add(bangs);

        const clip = boxMesh(0.11, 0.045, 0.04, accentMat, 0.19, 0.19, 0.24, false, false);
        clip.rotation.z = -0.25;
        headPivot.add(clip);
      } else {
        // Leo: short tousled hair tufts
        const tuftOffsets = [[-0.08, 0.30, 0.14, 0.3], [0.06, 0.32, 0.11, -0.2], [0.16, 0.27, 0.14, -0.5]];
        for (const [tx, ty, tz, rz] of tuftOffsets) {
          const tuft = new THREE.Mesh(new THREE.ConeGeometry(0.10, 0.20, 10), hairMat);
          tuft.position.set(tx, ty, tz);
          tuft.rotation.set(0.55, 0, rz);
          tuft.castShadow = true;
          headPivot.add(tuft);
        }
        const backCap = new THREE.Mesh(new THREE.SphereGeometry(0.32, 18, 14), hairMat);
        backCap.scale.set(0.98, 0.85, 0.72);
        backCap.position.set(0, 0.02, -0.10);
        headPivot.add(backCap);
      }

      // Eyes (with glossy highlights)
      const scleraMat = new THREE.MeshBasicMaterial({ color: 0xffffff });
      const pupilMat = new THREE.MeshPhongMaterial({ color: 0x1e2028, shininess: 90 });
      const shineMat = new THREE.MeshBasicMaterial({ color: 0xffffff });
      function makeEye(ex) {
        const eg = new THREE.Group();
        eg.position.set(ex, 0.025, 0.278);
        const sclera = new THREE.Mesh(new THREE.SphereGeometry(0.062, 12, 10), scleraMat);
        sclera.scale.set(1.0, 1.08, 0.45);
        const pupil = new THREE.Mesh(new THREE.SphereGeometry(0.044, 12, 10), pupilMat);
        pupil.scale.set(1.0, 1.12, 0.45);
        pupil.position.set(0, -0.002, 0.015);
        const shine = new THREE.Mesh(new THREE.SphereGeometry(0.016, 8, 8), shineMat);
        shine.position.set(-0.015, 0.018, 0.032);
        eg.add(sclera, pupil, shine);
        return eg;
      }
      const eyeL = makeEye(-0.112);
      const eyeR = makeEye(0.112);
      headPivot.add(eyeL, eyeR);

      // Eyebrows
      const browMat = new THREE.MeshLambertMaterial({ color: rgbHex(style.hair) });
      const browL = boxMesh(0.115, 0.030, 0.032, browMat, -0.112, 0.135, 0.285, false, false);
      const browR = boxMesh(0.115, 0.030, 0.032, browMat, 0.112, 0.135, 0.285, false, false);
      headPivot.add(browL, browR);

      // Mouth shapes
      const mouthGroup = new THREE.Group();
      mouthGroup.position.set(0, -0.135, 0.275);
      headPivot.add(mouthGroup);

      const mouthLineMat = new THREE.MeshLambertMaterial({ color: 0x382026 });
      const mouthSmile = new THREE.Mesh(new THREE.TorusGeometry(0.062, 0.014, 8, 18, Math.PI), mouthLineMat);
      mouthSmile.rotation.z = Math.PI;
      mouthSmile.position.set(0, 0.02, 0.012);

      const mouthFrown = new THREE.Mesh(new THREE.TorusGeometry(0.056, 0.014, 8, 18, Math.PI), mouthLineMat);
      mouthFrown.position.set(0, -0.032, 0.012);

      const mouthFlat = boxMesh(0.105, 0.024, 0.020, mouthLineMat, 0, -0.004, 0.012, false, false);

      const mouthOpen = new THREE.Group();
      const cavity = new THREE.Mesh(
        new THREE.SphereGeometry(0.062, 12, 10),
        new THREE.MeshLambertMaterial({ color: 0x993440 })
      );
      cavity.scale.set(1.18, 0.92, 0.42);
      const teeth = boxMesh(0.092, 0.026, 0.022, new THREE.MeshBasicMaterial({ color: 0xfdfcf8 }), 0, 0.028, 0.024, false, false);
      mouthOpen.add(cavity, teeth);
      mouthOpen.position.set(0, -0.01, 0.008);

      mouthGroup.add(mouthSmile, mouthFrown, mouthFlat, mouthOpen);

      return {
        root,
        hipPivot,
        bodyPivot,
        headPivot,
        leftArm,
        rightArm,
        leftLeg,
        rightLeg,
        eyeL,
        eyeR,
        browL,
        browR,
        mouthSmile,
        mouthFrown,
        mouthFlat,
        mouthOpen,
      };
    }

    const SLOT_COORDS = {
      left_seat:    { x: -1.65, z: 0.00, rotY: 0.22 },
      right_seat:   { x:  1.65, z: 0.00, rotY: -0.22 },
      left_stand:   { x: -1.55, z: 0.05, rotY: 0.24 },
      center_stand: { x:  0.00, z: 0.15, rotY: 0.00 },
      right_stand:  { x:  1.55, z: 0.05, rotY: -0.24 },
    };

    let renderer, scene, camera;
    const rooms = {};
    const chars = {};

    function computeCamera(roomName, shotIdx, speakerId, cast, progress) {
      const ease = 0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, Math.max(0, progress)));
      const speakerMember = cast.find(m => m.id.toUpperCase() === speakerId);
      const spSlot = speakerMember ? (SLOT_COORDS[speakerMember.slot] || SLOT_COORDS.center_stand) : null;

      if (speakerId === "NARRATOR" || !spSlot) {
        // Gentle cinematic establishing dolly/drift
        const dir = shotIdx % 2 === 0 ? 1 : -1;
        const startX = -0.55 * dir;
        const endX = 0.55 * dir;
        const z = roomName === "hallway" ? 5.15 - ease * 0.48 : 5.35 - ease * 0.45;
        return {
          pos: [startX + (endX - startX) * ease, roomName === "hallway" ? 1.85 : 1.92, z],
          target: [0, 1.32, -0.35],
        };
      }

      const mode = shotIdx % 3;
      if (mode === 0 && cast.length >= 2) {
        // Two-shot biased slightly toward the speaker
        const sx = spSlot.x;
        const camX = -sx * 0.35 + (sx * 0.18 * ease);
        return {
          pos: [camX, 1.72, 4.35 - ease * 0.32],
          target: [sx * 0.26, 1.38, 0.0],
        };
      }
      if (mode === 1 || cast.length === 1) {
        // Speaker medium close-up with gentle push-in
        const headY = (speakerMember.pose === "sit") ? 1.48 : 1.60;
        const camOffset = spSlot.x >= 0 ? -0.42 : 0.42;
        return {
          pos: [spSlot.x + camOffset, headY + 0.16, 3.05 - ease * 0.30],
          target: [spSlot.x, headY - 0.05, spSlot.z],
        };
      }
      // Subtle side-angle medium two-shot
      const sign = spSlot.x >= 0 ? 1 : -1;
      return {
        pos: [sign * 1.15 - sign * 0.28 * ease, 1.78, 4.55],
        target: [sign * 0.12, 1.38, -0.15],
      };
    }

    function applyCharacter(rig, member, isSpeaker, t, mouthLevel, blinkPhase) {
      const slot = SLOT_COORDS[member.slot] || SLOT_COORDS.center_stand;
      const isSit = member.pose === "sit";
      const eyes = member.eyes || "open";

      // Hop gently on start of speaking line
      const hop = (isSpeaker && t < 0.20) ? Math.sin((t / 0.20) * Math.PI) * 0.07 : 0;
      const breathe = Math.sin(t * 2.1 + blinkPhase) * 0.016;

      rig.root.position.set(slot.x, (isSit ? -0.12 : 0.0) + hop, slot.z);
      rig.root.rotation.y = slot.rotY;

      // Seated vs standing leg posture
      if (isSit) {
        rig.leftLeg.legPivot.rotation.x = -Math.PI / 2;
        rig.rightLeg.legPivot.rotation.x = -Math.PI / 2;
        rig.leftLeg.kneePivot.rotation.x = Math.PI / 2;
        rig.rightLeg.kneePivot.rotation.x = Math.PI / 2;
      } else {
        rig.leftLeg.legPivot.rotation.x = 0;
        rig.rightLeg.legPivot.rotation.x = 0;
        rig.leftLeg.kneePivot.rotation.x = 0;
        rig.rightLeg.kneePivot.rotation.x = 0;
      }

      // Subtle torso breathing & talk nod
      rig.bodyPivot.position.y = breathe;
      rig.bodyPivot.rotation.x = isSpeaker ? 0.03 + mouthLevel * 0.04 : 0.0;
      rig.headPivot.rotation.x = isSpeaker
        ? Math.sin(t * 4.5) * 0.045 * mouthLevel
        : Math.sin(t * 1.4 + blinkPhase) * 0.02;
      rig.headPivot.rotation.y = isSpeaker
        ? Math.sin(t * 1.7) * 0.07
        : Math.sin(t * 0.8 + blinkPhase) * 0.04;

      // Arm gestures
      const talkSwing = isSpeaker ? (0.14 + mouthLevel * 0.22) * Math.sin(t * 5.2) : 0;
      rig.leftArm.rotation.z = -0.14 - (isSpeaker ? 0.06 : 0);
      rig.rightArm.rotation.z = 0.14 + (isSpeaker ? 0.06 : 0);
      rig.leftArm.rotation.x = isSit ? -0.42 + talkSwing * 0.5 : talkSwing;
      rig.rightArm.rotation.x = isSit ? -0.42 - talkSwing * 0.5 : -0.06 - talkSwing;

      // Blinking
      const blinkCycle = (t + blinkPhase) % 3.8;
      const isBlink = blinkCycle < 0.125;
      const eyeScaleY = isBlink ? 0.10 : (eyes === "happy" ? 0.62 : 1.0);
      rig.eyeL.scale.y = eyeScaleY;
      rig.eyeR.scale.y = eyeScaleY;

      // Eyebrow expression
      if (eyes === "worried") {
        rig.browL.rotation.z = 0.28;
        rig.browR.rotation.z = -0.28;
        rig.browL.position.y = 0.142;
        rig.browR.position.y = 0.142;
      } else if (eyes === "happy") {
        rig.browL.rotation.z = 0.08;
        rig.browR.rotation.z = -0.08;
        rig.browL.position.y = 0.156;
        rig.browR.position.y = 0.156;
      } else {
        rig.browL.rotation.z = 0;
        rig.browR.rotation.z = 0;
        rig.browL.position.y = 0.135;
        rig.browR.position.y = 0.135;
      }

      // Continuous lip-sync mouth
      const speakingOpen = isSpeaker && mouthLevel > 0.08;
      rig.mouthOpen.visible = speakingOpen;
      rig.mouthSmile.visible = !speakingOpen && eyes === "happy";
      rig.mouthFrown.visible = !speakingOpen && eyes === "worried";
      rig.mouthFlat.visible = !speakingOpen && eyes !== "happy" && eyes !== "worried";
      if (speakingOpen) {
        rig.mouthOpen.scale.set(0.95 + mouthLevel * 0.22, 0.35 + mouthLevel * 0.95, 1.0);
      }
    }

    window.__scene = {
      init(width, height, castStyles) {
        try {
          const canvas = document.getElementById("c");
          renderer = new THREE.WebGLRenderer({
            canvas,
            antialias: false,
            powerPreference: "default",
            preserveDrawingBuffer: true,
          });
          renderer.setPixelRatio(1);
          renderer.setSize(width, height, false);
          renderer.outputColorSpace = THREE.SRGBColorSpace;
          renderer.toneMapping = THREE.ACESFilmicToneMapping;
          renderer.toneMappingExposure = 1.08;
          renderer.shadowMap.enabled = true;
          renderer.shadowMap.type = THREE.PCFShadowMap;

          scene = new THREE.Scene();
          scene.background = new THREE.Color(0x283242);
          scene.fog = new THREE.Fog(0x283242, 11, 24);

          camera = new THREE.PerspectiveCamera(42, width / height, 0.1, 45);

          rooms.classroom_wide = createClassroom();
          rooms.hallway = createHallway();
          scene.add(rooms.classroom_wide);
          scene.add(rooms.hallway);

          for (const [id, st] of Object.entries(castStyles)) {
            if (id === "NARRATOR") continue;
            const rig = createCharacter(id, st);
            rig.root.visible = false;
            chars[id] = rig;
            scene.add(rig.root);
          }

          window.__sceneReady = true;
          return { ok: true };
        } catch (err) {
          window.__sceneError = String(err && err.stack ? err.stack : err);
          return { ok: false, error: window.__sceneError };
        }
      },

      renderFrame(p) {
        const roomName = rooms[p.room] ? p.room : "classroom_wide";
        rooms.classroom_wide.visible = (roomName === "classroom_wide");
        rooms.hallway.visible = (roomName === "hallway");

        const bgCol = roomName === "hallway" ? 0x26303d : 0x3b4450;
        scene.background.setHex(bgCol);
        scene.fog.color.setHex(bgCol);

        for (const rig of Object.values(chars)) {
          rig.root.visible = false;
        }

        const cast = p.cast || [];
        const sp = (p.speaker || "NARRATOR").toUpperCase();
        cast.forEach((member, idx) => {
          const id = member.id.toUpperCase();
          const rig = chars[id];
          if (!rig) return;
          rig.root.visible = true;
          applyCharacter(rig, member, id === sp, p.t, p.mouthLevel || 0, 1.3 + idx * 1.15);
        });

        const camPose = computeCamera(roomName, p.shotIdx || 0, sp, cast, p.progress || 0);
        camera.position.set(camPose.pos[0], camPose.pos[1], camPose.pos[2]);
        camera.lookAt(camPose.target[0], camPose.target[1], camPose.target[2]);

        renderer.render(scene, camera);
        return renderer.domElement.toDataURL("image/jpeg", 0.94);
      },
    };

    window.__moduleLoaded = true;
  </script>
</body>
</html>
"""


# ---------- UTILITIES ----------
def log(msg: str):
    """Print immediately so GitHub Actions shows live progress."""
    print(msg, flush=True)


def check_ffmpeg():
    if not shutil.which("ffmpeg"):
        sys.exit("ERROR: ffmpeg not found on PATH. Install FFmpeg and restart your terminal.")


def load_font(size: int):
    candidates = [
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


# ---------- THREE.JS HEADLESS RENDERER ----------
class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


class Scene3DRenderer:
    """Keeps one headless Chromium + Three.js WebGL2 page alive for all shots."""

    def __init__(self, render_w: int, render_h: int):
        self.render_w = render_w
        self.render_h = render_h
        self._tmpdir = None
        self._server = None
        self._pw = None
        self._browser = None
        self.page = None

    def start(self):
        from playwright.sync_api import sync_playwright

        self._tmpdir = tempfile.TemporaryDirectory()
        html_path = Path(self._tmpdir.name) / "scene.html"
        html_path.write_text(SCENE_HTML, encoding="utf-8")

        handler = functools.partial(QuietHandler, directory=self._tmpdir.name)
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{port}/scene.html"

        self._pw = sync_playwright().start()

        arg_tiers = [
            ["--no-sandbox", "--disable-dev-shm-usage", "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
            ["--no-sandbox", "--disable-dev-shm-usage", "--use-gl=angle", "--use-angle=swiftshader-webgl", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
            ["--no-sandbox", "--disable-dev-shm-usage", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
        ]

        last_err = None
        for tier_idx, launch_args in enumerate(arg_tiers, 1):
            log(f"Launching headless Chromium (SwiftShader WebGL tier {tier_idx}/{len(arg_tiers)})...")
            browser = None
            try:
                browser = self._pw.chromium.launch(headless=True, args=launch_args)
                page = browser.new_page(viewport={"width": self.render_w, "height": self.render_h})
                console_errors = []
                page.on("pageerror", lambda err: console_errors.append(str(err)))
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_function("window.__moduleLoaded === true", timeout=60000)
                res = page.evaluate(
                    "([w, h, styles]) => window.__scene.init(w, h, styles)",
                    [self.render_w, self.render_h, CAST_STYLE],
                )
                if not res or not res.get("ok"):
                    raise RuntimeError(res.get("error") if res else "WebGL scene init failed.")
                self._browser = browser
                self.page = page
                log(f"WebGL 3D scene ready ({self.render_w}x{self.render_h} -> {W}x{H}).")
                return
            except Exception as exc:
                last_err = exc
                log(f"  [3D] Tier {tier_idx} failed: {exc}")
                if browser is not None:
                    try:
                        browser.close()
                    except Exception:
                        pass

        self.close()
        raise RuntimeError(f"Could not start headless WebGL 3D renderer: {last_err}")

    def render_frame_rgb(self, payload: dict) -> Image.Image:
        data_url = self.page.evaluate("p => window.__scene.renderFrame(p)", payload)
        raw_jpg = base64.b64decode(data_url.split(",", 1)[1])
        img = Image.open(io.BytesIO(raw_jpg)).convert("RGB")
        if img.size != (W, H):
            img = img.resize((W, H), Image.Resampling.BILINEAR)
        return img

    def close(self):
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None
        if self._server is not None:
            try:
                self._server.shutdown()
            except Exception:
                pass
            self._server = None
        if self._tmpdir is not None:
            try:
                self._tmpdir.cleanup()
            except Exception:
                pass
            self._tmpdir = None


# ---------- STORY GENERATION ----------
def build_demo_story(quick_test: bool) -> dict:
    shots = [
        {"room": "classroom_wide", "speaker": "NARRATOR", "text": "Room Seven was always quiet before the first bell, except for the squeak of desk chair four.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "worried"}]},
        {"room": "classroom_wide", "speaker": "MIA", "text": "Okay, breathe. First day in a new school. Just sit near the window and don't trip on your own backpack.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "worried"}]},
        {"room": "hallway", "speaker": "LEO", "text": "Wait, I definitely grabbed the wrong locker schedule. Room Seven... left door, right door?", "cast": [{"id": "LEO", "slot": "center_stand", "pose": "stand", "eyes": "worried"}]},
        {"room": "classroom_wide", "speaker": "LEO", "text": "Hey! Is anyone sitting here, or is this seat officially reserved for someone invisible?", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "open"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "happy"}]},
        {"room": "classroom_wide", "speaker": "MIA", "text": "Unless my backpack counts as a transfer student, it's all yours.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "happy"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "happy"}]},
        {"room": "classroom_wide", "speaker": "NARRATOR", "text": "And that was how a very awkward Monday turned into the weirdest treasure hunt the school had ever seen.", "cast": [{"id": "MIA", "slot": "left_seat", "pose": "sit", "eyes": "happy"}, {"id": "LEO", "slot": "right_seat", "pose": "sit", "eyes": "happy"}]},
    ]
    if quick_test:
        return {"title": "Save Me a Seat 3D (Test)", "shots": shots}
    log("TIP: Demo mode creates a short sample. Use --mode file or --mode auto for full 10-12 minute episodes.")
    return {"title": "Save Me a Seat 3D (Demo)", "shots": shots}


def generate_long_story_with_gemini(topic: str, target_min: float, target_max: float) -> dict:
    """Generates a 4-act 10-12 minute episode (~1,500-1,850 spoken words) via Gemini API."""
    from google import genai
    from pydantic import BaseModel, Field

    class CastMember(BaseModel):
        id: str = Field(description="MIA or LEO")
        slot: str = Field(description="left_seat, right_seat, left_stand, center_stand, or right_stand")
        pose: str = Field(description="sit or stand")
        eyes: str = Field(description="open, worried, or happy")

    class Shot(BaseModel):
        room: str = Field(description="classroom_wide or hallway")
        speaker: str = Field(description="MIA, LEO, or NARRATOR")
        text: str = Field(description="Natural spoken line, 1-2 sentences (14-28 words).")
        cast: list[CastMember]

    class ActScript(BaseModel):
        shots: list[Shot]

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        sys.exit("ERROR: Set GEMINI_API_KEY environment variable first (or use --mode file / demo).")

    client = genai.Client(api_key=api_key)
    model_id = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
    target_words = int(((target_min + target_max) / 2) * 150)
    words_per_act = max(250, target_words // 4)

    acts = [
        ("Act 1: Hook & Setup", "Introduce the problem fast in the first 30 seconds and raise a clear mystery or goal."),
        ("Act 2: Rising Complications", "Mia and Leo try solving it, run into a funny setback, and uncover a surprising clue."),
        ("Act 3: Midpoint Twist", "Everything they assumed flips upside down and the stakes rise."),
        ("Act 4: Climax & Warm Ending", "Resolve the mystery cleanly with a satisfying payoff and a quick closing beat."),
    ]
    all_shots = []
    recap = ""
    for act_name, act_goal in acts:
        log(f"Writing {act_name} (~{words_per_act} words) with {model_id}...")
        prompt = (
            f"Write {act_name} of a fun, wholesome, original school-story YouTube episode titled around: '{topic}'.\n"
            f"Goal for this act: {act_goal}\n"
            f"Target spoken length for THIS ACT: roughly {words_per_act} words across 22-30 shots.\n"
            f"Previous act recap: {recap or 'None (this is the opening).'}\n"
            "Rules: Use only characters MIA and LEO (plus NARRATOR). Keep dialogue punchy and varied. "
            "Use 'classroom_wide' with seated slots (left_seat/right_seat, pose='sit') OR 'hallway' with "
            "standing slots (left_stand/center_stand/right_stand, pose='stand'). Never repeat the same room for more than 6 shots straight."
        )
        interaction = client.interactions.create(
            model=model_id,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": ActScript.model_json_schema(),
            },
        )
        act = ActScript.model_validate_json(interaction.output_text)
        act_dicts = [s.model_dump() for s in act.shots]
        all_shots.extend(act_dicts)
        recap = " ".join(s["text"] for s in act_dicts[-4:])

    story = {"title": topic, "shots": all_shots}
    out_json = BUILD_DIR / "story.json"
    out_json.write_text(json.dumps(story, indent=2), encoding="utf-8")
    log(f"Saved {len(all_shots)} shots to {out_json}.")
    return story


# ---------- TTS + AUDIO ANALYSIS ----------
_KOKORO_PIPELINE = None


def _write_silence_wav(wav_path: Path, seconds: float = 1.0) -> float:
    silence = np.zeros(max(1, int(round(SR * seconds))), dtype=np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(silence.tobytes())
    return len(silence) / float(SR)


def _normalize_audio_to_wav(raw_audio: Path, wav_path: Path) -> float:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(raw_audio),
            "-af", f"apad=pad_dur={GAP_SEC}",
            "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le",
            str(wav_path),
        ],
        check=True,
    )
    raw_audio.unlink(missing_ok=True)
    with wave.open(str(wav_path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


async def _edge_save_async(text: str, voice: str, out_path: Path):
    import edge_tts

    comm = edge_tts.Communicate(text=text, voice=voice)
    await asyncio.wait_for(comm.save(str(out_path)), timeout=EDGE_TIMEOUT_SEC)


def _try_gtts(text: str, raw_mp3: Path) -> bool:
    try:
        from gtts import gTTS
    except ImportError:
        return False
    try:
        gTTS(text=text, lang="en").save(str(raw_mp3))
        return raw_mp3.exists() and raw_mp3.stat().st_size > 200
    except Exception as exc:
        log(f"  [TTS] gTTS backup failed: {exc}")
        return False


def _try_espeak(text: str, raw_wav: Path) -> bool:
    for bin_name in ("espeak-ng", "espeak"):
        exe = shutil.which(bin_name)
        if exe:
            try:
                subprocess.run([exe, "-s", "160", "-w", str(raw_wav), text], check=True)
                return raw_wav.exists() and raw_wav.stat().st_size > 200
            except Exception as exc:
                log(f"  [TTS] {bin_name} backup failed: {exc}")
    return False


def synthesize_line(text: str, speaker: str, wav_path: Path, tts_engine: str) -> float:
    style = CAST_STYLE.get(speaker.upper(), CAST_STYLE["NARRATOR"])
    raw_mp3 = wav_path.with_suffix(".mp3")
    raw_wav = wav_path.with_suffix(".raw.wav")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()

    if not text:
        return _write_silence_wav(wav_path, 1.5)
    if not re.search(r"[A-Za-z0-9]", text):
        return _write_silence_wav(wav_path, 0.7)

    if tts_engine == "kokoro":
        global _KOKORO_PIPELINE
        import soundfile as sf
        from kokoro import KPipeline

        if _KOKORO_PIPELINE is None:
            _KOKORO_PIPELINE = KPipeline(lang_code="a")
        chunks = []
        for _, _, audio in _KOKORO_PIPELINE(text, voice=style["kokoro_voice"], speed=1.0):
            if audio is None:
                continue
            if hasattr(audio, "cpu"):
                audio = audio.cpu().numpy()
            chunks.append(audio)
        if not chunks:
            raise RuntimeError(f"Kokoro returned no audio for: {text}")
        sf.write(str(raw_wav), np.concatenate(chunks), 24000, format="WAV")
        return _normalize_audio_to_wav(raw_wav, wav_path)

    if tts_engine == "gtts":
        if _try_gtts(text, raw_mp3):
            return _normalize_audio_to_wav(raw_mp3, wav_path)
        raise RuntimeError("gTTS failed or is not installed (run: pip install gtts).")

    if tts_engine == "espeak":
        if _try_espeak(text, raw_wav):
            return _normalize_audio_to_wav(raw_wav, wav_path)
        raise RuntimeError("espeak-ng/espeak is not installed.")

    voices = style.get("edge_voices") or [style["edge_voice"]]
    plan = [voices[0], voices[0]] + voices[1:5]
    waits = [1.5, 3.0, 4.0, 6.0, 8.0, 0.0]
    last_err = None
    for idx, voice in enumerate(plan):
        raw_mp3.unlink(missing_ok=True)
        try:
            asyncio.run(_edge_save_async(text, voice, raw_mp3))
            if raw_mp3.exists() and raw_mp3.stat().st_size > 200:
                return _normalize_audio_to_wav(raw_mp3, wav_path)
            raise RuntimeError("Empty audio returned by edge-tts.")
        except Exception as exc:
            last_err = exc
            if idx < len(plan) - 1:
                delay = waits[idx] + random.uniform(0.2, 0.8)
                log(f"  [TTS] {voice} failed ({type(exc).__name__}). Retrying in {delay:.1f}s...")
                time.sleep(delay)

    if _try_gtts(text, raw_mp3):
        log("  [TTS] Edge blocked; using gTTS backup voice.")
        return _normalize_audio_to_wav(raw_mp3, wav_path)
    if _try_espeak(text, raw_wav):
        log("  [TTS] Edge blocked; using espeak backup voice.")
        return _normalize_audio_to_wav(raw_wav, wav_path)

    raise RuntimeError(
        f"All Edge TTS attempts failed ({last_err}). Re-run later or add `gtts` to `pip install` in "
        "`.github/workflows/render_episode.yml` for an automatic backup voice."
    )


def compute_mouth_levels(wav_path: Path, total_frames: int, fps: int) -> list[float]:
    """Compute smooth normalized [0..1] mouth openness envelope per video frame."""
    with wave.open(str(wav_path), "rb") as wf:
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        sr = wf.getframerate()

    rms = np.zeros(total_frames, dtype=np.float32)
    for i in range(total_frames):
        s0 = int(i * sr / fps)
        s1 = min(len(data), int((i + 1) * sr / fps))
        if s1 > s0:
            rms[i] = float(np.sqrt(np.mean(data[s0:s1] ** 2)))

    nonzero = rms[rms > 0.005]
    if len(nonzero) == 0:
        return [0.0] * total_frames

    floor = float(max(0.015, np.percentile(nonzero, 35) * 0.55))
    peak = float(max(floor + 0.04, np.percentile(nonzero, 92)))
    levels = []
    prev = 0.0
    for v in rms:
        raw = 0.0 if v <= floor else min(1.0, (float(v) - floor) / (peak - floor))
        sm = prev * 0.35 + raw * 0.65
        levels.append(round(sm, 3))
        prev = sm
    return levels


def _wrap_by_pixels(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines = []
    cur = words[0]
    for w in words[1:]:
        candidate = f"{cur} {w}"
        if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
            cur = candidate
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def make_caption_pill(speaker: str, text: str) -> Image.Image:
    tag_color = CAST_STYLE.get(speaker.upper(), CAST_STYLE["NARRATOR"])["tag_color"]
    box_w = 1040
    pad_x = 28
    max_text_w = box_w - pad_x * 2

    dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    f_tag = load_font(22)
    f_txt = load_font(28)
    lines = _wrap_by_pixels(dummy, text, f_txt, max_text_w)
    line_step = 34
    if len(lines) > 3:
        f_txt = load_font(24)
        lines = _wrap_by_pixels(dummy, text, f_txt, max_text_w)[:3]
        line_step = 30

    box_h = 40 + len(lines) * line_step + 16
    pill_h = max(140, box_h + 16)
    pill = Image.new("RGBA", (W, pill_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(pill)

    x0 = (W - box_w) // 2
    y1 = pill_h - 8
    y0 = y1 - box_h
    d.rounded_rectangle([x0, y0, x0 + box_w, y1], radius=20, fill=(18, 22, 30, 215), outline=(255, 255, 255, 45), width=2)
    d.text((x0 + pad_x, y0 + 10), speaker.upper(), fill=tag_color + (255,), font=f_tag)
    for idx, line in enumerate(lines):
        d.text((x0 + pad_x, y0 + 40 + idx * line_step), line, fill=(248, 248, 252, 255), font=f_txt)
    return pill


# ---------- SHOT RENDERING & CONCAT ----------
def render_shot_3d(idx: int, shot: dict, wav_path: Path, dur: float, out_mp4: Path, renderer: Scene3DRenderer, fps: int):
    total_frames = max(1, math.ceil(dur * fps))
    speaker = shot.get("speaker", "NARRATOR").upper()
    room = shot.get("room", "classroom_wide")
    cast = shot.get("cast", [])

    mouth_levels = compute_mouth_levels(wav_path, total_frames, fps)
    caption_pill = make_caption_pill(speaker, shot.get("text", ""))
    pill_y = H - caption_pill.height - 8

    enc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "rawvideo", "-vcodec", "rawvideo",
            "-s", f"{W}x{H}", "-pix_fmt", "rgb24", "-r", str(fps),
            "-i", "-",
            "-i", str(wav_path),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", str(SR), "-ac", "2",
            "-shortest",
            str(out_mp4),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        for f_idx in range(total_frames):
            t = f_idx / float(fps)
            progress = f_idx / float(max(1, total_frames - 1))
            frame = renderer.render_frame_rgb({
                "room": room,
                "speaker": speaker,
                "cast": cast,
                "shotIdx": idx,
                "t": t,
                "progress": progress,
                "mouthLevel": mouth_levels[f_idx],
            })
            frame.paste(caption_pill, (0, pill_y), caption_pill)
            enc.stdin.write(frame.tobytes())
        enc.stdin.close()
    except BrokenPipeError:
        pass

    enc_err = enc.stderr.read().decode("utf-8", errors="replace").strip()
    enc.stderr.close()
    if enc.wait() != 0:
        raise RuntimeError(f"FFmpeg encode failed on shot {idx}: {enc_err}")


def concat_shots(shot_paths: list[Path], out_mp4: Path):
    list_file = BUILD_DIR / "concat.txt"
    lines = []
    for p in shot_paths:
        safe = p.name.replace("'", "'\\''")
        lines.append(f"file '{safe}'")
    list_file.write_text("\n".join(lines), encoding="utf-8")
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", str(out_mp4)],
        cwd=str(BUILD_DIR),
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(description="Automated True 3D (Three.js) long-form video builder.")
    parser.add_argument("--mode", choices=["demo", "file", "auto"], default="demo")
    parser.add_argument("--tts", choices=["edge", "kokoro", "gtts", "espeak"], default="edge")
    parser.add_argument("--story", type=str, help="Path to story.json (for --mode file)")
    parser.add_argument("--topic", type=str, default="The Mystery Note Left in Room 7")
    parser.add_argument("--target-min", type=float, default=10.0)
    parser.add_argument("--target-max", type=float, default=12.0)
    parser.add_argument("--fps", type=int, default=15, help="Frames per second (15 fast default; 24 full cinema)")
    parser.add_argument("--render-scale", type=float, default=0.75, help="3D WebGL scale vs 1280x720 (0.75 = 960x540 -> 720p captions)")
    parser.add_argument("--test", action="store_true", help="Quick ~30-second test run")
    parser.add_argument("--out", type=str, default=str(OUT_DIR / "episode.mp4"))
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args()

    fps = max(8, min(60, int(args.fps)))
    scale = max(0.5, min(1.0, float(args.render_scale)))
    rw = max(320, int(round(W * scale / 2)) * 2)
    rh = max(180, int(round(H * scale / 2)) * 2)

    t_start = time.time()
    check_ffmpeg()
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    if args.mode == "file":
        if not args.story:
            sys.exit("ERROR: Pass --story path/to/story.json with --mode file.")
        story_path = Path(args.story)
        if not story_path.exists():
            sys.exit(f"ERROR: Story file not found: {story_path}")
        story = json.loads(story_path.read_text(encoding="utf-8-sig"))
    elif args.mode == "auto":
        story = generate_long_story_with_gemini(args.topic, args.target_min, args.target_max)
    else:
        story = build_demo_story(args.test)

    shots = story["shots"]
    log(f"Synthesizing audio for {len(shots)} shots using {args.tts}...")
    wavs, durs = [], []
    for i, shot in enumerate(shots):
        wp = BUILD_DIR / f"shot_{i:03d}.wav"
        dur = synthesize_line(shot["text"], shot.get("speaker", "NARRATOR"), wp, args.tts)
        wavs.append(wp)
        durs.append(dur)
        log(f"  Audio {i + 1}/{len(shots)} ({shot.get('speaker', 'NARRATOR')}): {dur:.1f}s")
        if args.tts == "edge" and i < len(shots) - 1:
            time.sleep(random.uniform(0.25, 0.55))

    total_sec = sum(durs)
    log(f"Total audio length: {total_sec / 60:.2f} minutes ({total_sec:.1f}s) | 3D output: {rw}x{rh} -> {W}x{H} @ {fps}fps")
    if not args.test and total_sec < args.target_min * 60:
        log(f"WARNING: Under {args.target_min} min! Add more shots (about ~150 words/min) to hit {args.target_min}-{args.target_max} min.")
    elif not args.test and total_sec > args.target_max * 60:
        log(f"WARNING: Over {args.target_max} min! Trim a few shots if you want to stay under {args.target_max} min.")

    renderer = Scene3DRenderer(rw, rh)
    shot_mp4s = []
    try:
        renderer.start()
        for i, (shot, wp, dur) in enumerate(zip(shots, wavs, durs)):
            s_t0 = time.time()
            mp4 = BUILD_DIR / f"shot_{i:03d}.mp4"
            log(f"Rendering 3D shot {i + 1}/{len(shots)} ({dur:.1f}s)...")
            render_shot_3d(i, shot, wp, dur, mp4, renderer, fps)
            log(f"  Shot {i + 1}/{len(shots)} finished in {time.time() - s_t0:.1f}s")
            shot_mp4s.append(mp4)
    finally:
        renderer.close()

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    log("Joining all 3D shots into final MP4...")
    concat_shots(shot_mp4s, out_path)
    log(f"DONE -> {out_path} ({total_sec / 60:.2f} min) | elapsed {time.time() - t_start:.1f}s")

    if not args.keep_temp:
        for p in wavs + shot_mp4s + [BUILD_DIR / "concat.txt"]:
            p.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
