import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';

export interface BloomRenderPipeline {
  render: () => void;
  setSize: (width: number, height: number, pixelRatio: number) => void;
  dispose: () => void;
}

export interface FresnelMembraneMaterial extends THREE.ShaderMaterial {
  uniforms: {
    uColor: { value: THREE.Color };
    uOpacity: { value: number };
    uIntensity: { value: number };
  };
}

function stableHash(input: string): number {
  let h = 2166136261;
  for (let i = 0; i < input.length; i++) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

export function createGlowTexture(): THREE.CanvasTexture {
  const canvas = document.createElement('canvas');
  canvas.width = 96;
  canvas.height = 96;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const grad = ctx.createRadialGradient(48, 48, 2, 48, 48, 46);
    grad.addColorStop(0, 'rgba(255,255,255,1)');
    grad.addColorStop(0.24, 'rgba(255,255,255,0.74)');
    grad.addColorStop(0.58, 'rgba(255,255,255,0.18)');
    grad.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, 96, 96);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.needsUpdate = true;
  return tex;
}

export function createNebulaTexture(): THREE.CanvasTexture {
  const canvas = document.createElement('canvas');
  canvas.width = 128;
  canvas.height = 128;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const grad = ctx.createRadialGradient(64, 64, 6, 64, 64, 64);
    grad.addColorStop(0, 'rgba(255,255,255,0.36)');
    grad.addColorStop(0.45, 'rgba(255,255,255,0.14)');
    grad.addColorStop(0.78, 'rgba(255,255,255,0.03)');
    grad.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, 128, 128);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.needsUpdate = true;
  return tex;
}

export function createRippleTexture(): THREE.CanvasTexture {
  const canvas = document.createElement('canvas');
  canvas.width = 160;
  canvas.height = 160;
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const cx = 80;
    const cy = 80;
    const rings = [
      { r: 34, width: 3.2, alpha: 0.72 },
      { r: 52, width: 2.2, alpha: 0.44 },
      { r: 69, width: 1.5, alpha: 0.2 },
    ];
    for (const ring of rings) {
      ctx.beginPath();
      ctx.arc(cx, cy, ring.r, 0, Math.PI * 2);
      ctx.strokeStyle = `rgba(255,255,255,${ring.alpha})`;
      ctx.lineWidth = ring.width;
      ctx.stroke();
    }
    const soft = ctx.createRadialGradient(cx, cy, 18, cx, cy, 78);
    soft.addColorStop(0, 'rgba(255,255,255,0.18)');
    soft.addColorStop(0.55, 'rgba(255,255,255,0.06)');
    soft.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = soft;
    ctx.fillRect(0, 0, 160, 160);
  }
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.needsUpdate = true;
  return tex;
}

export function createSomaGeometry(radius = 0.62, seed = 0): THREE.SphereGeometry {
  const geo = new THREE.SphereGeometry(radius, 28, 20);
  const posAttr = geo.attributes.position;
  if (posAttr?.array) {
    const arr = posAttr.array;
    for (let i = 0; i < arr.length; i += 3) {
      const x = arr[i];
      const y = arr[i + 1];
      const z = arr[i + 2];
      const lobe =
        1 +
        0.11 * Math.sin(x * 3.8 + seed * 1.7) * Math.cos(y * 3.4 - seed) +
        0.08 * Math.cos(z * 4.2 + seed * 2.3);
      arr[i] = x * lobe;
      arr[i + 1] = y * (0.94 + (lobe - 1) * 0.9);
      arr[i + 2] = z * lobe;
    }
    posAttr.needsUpdate = true;
    geo.computeVertexNormals();
  }
  return geo;
}

const FRESNEL_VERTEX = `
varying vec3 vNormalView;
varying vec3 vViewPos;
void main() {
  vec4 mvPos = modelViewMatrix * vec4(position, 1.0);
  vViewPos = -mvPos.xyz;
  vNormalView = normalize(normalMatrix * normal);
  gl_Position = projectionMatrix * mvPos;
}
`;

const FRESNEL_FRAGMENT = `
uniform vec3 uColor;
uniform float uOpacity;
uniform float uIntensity;
varying vec3 vNormalView;
varying vec3 vViewPos;
void main() {
  vec3 n = normalize(vNormalView);
  vec3 v = normalize(vViewPos);
  float ndotv = clamp(abs(dot(n, v)), 0.0, 1.0);
  float rim = pow(1.0 - ndotv, 1.95);
  float cytoplasm = 0.08 + 0.14 * ndotv;
  float alpha = clamp((cytoplasm + rim * 0.88) * uOpacity, 0.0, 1.0);
  vec3 col = uColor * (0.28 + rim * (0.85 + uIntensity * 0.62));
  gl_FragColor = vec4(col, alpha);
}
`;

export function createFresnelMembraneMaterial(
  colorHex: string,
  opacity = 0.9,
  intensity = 0.7,
): FresnelMembraneMaterial {
  return new THREE.ShaderMaterial({
    uniforms: {
      uColor: { value: new THREE.Color(colorHex) },
      uOpacity: { value: opacity },
      uIntensity: { value: intensity },
    },
    vertexShader: FRESNEL_VERTEX,
    fragmentShader: FRESNEL_FRAGMENT,
    transparent: true,
    depthWrite: false,
    side: THREE.FrontSide,
    blending: THREE.AdditiveBlending,
  }) as FresnelMembraneMaterial;
}

export function createBloomComposer(
  renderer: THREE.WebGLRenderer,
  scene: THREE.Scene,
  camera: THREE.Camera,
  width: number,
  height: number,
  options?: { strength?: number; radius?: number; threshold?: number },
): BloomRenderPipeline {
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.1;
  const pixelRatio = Math.min(window.devicePixelRatio || 1, 2);

  try {
    const composer = new EffectComposer(renderer);
    composer.setPixelRatio(pixelRatio);
    composer.setSize(width, height);
    const renderPass = new RenderPass(scene, camera);
    const bloomPass = new UnrealBloomPass(
      new THREE.Vector2(Math.max(1, width), Math.max(1, height)),
      options?.strength ?? 0.44,
      options?.radius ?? 0.4,
      options?.threshold ?? 0.38,
    );
    const outputPass = new OutputPass();
    composer.addPass(renderPass);
    composer.addPass(bloomPass);
    composer.addPass(outputPass);
    return {
      render: () => {
        composer.render();
      },
      setSize: (w, h, pr) => {
        composer.setPixelRatio(pr);
        composer.setSize(Math.max(1, w), Math.max(1, h));
        bloomPass.setSize(Math.max(1, w), Math.max(1, h));
      },
      dispose: () => {
        bloomPass.dispose();
        outputPass.dispose();
        composer.dispose();
      },
    };
  } catch {
    return {
      render: () => {
        renderer.render(scene, camera);
      },
      setSize: () => {},
      dispose: () => {},
    };
  }
}

export function addBioMicroscopyBackdrop(
  scene: THREE.Scene,
  glowTexture: THREE.Texture,
  nebulaTexture: THREE.Texture,
  boundsRadius: number,
  extraPositions: Array<[number, number, number]> = [],
): void {
  scene.background = new THREE.Color('#041117');
  scene.fog = new THREE.FogExp2('#041117', 0.0155);

  // Out-of-focus deep ocean-teal microscope depth-of-field bokeh cells (strictly non-cosmic)
  const bokehCount = 38;
  for (let i = 0; i < bokehCount; i++) {
    const h = stableHash(`bokeh_${i}`);
    const phi = Math.acos(1 - (2 * (i + 0.5)) / bokehCount);
    const theta = Math.PI * (1 + Math.sqrt(5)) * i;
    const r = boundsRadius * (1.28 + (h % 90) / 80);
    const mat = new THREE.SpriteMaterial({
      map: nebulaTexture,
      color: i % 4 === 0 ? '#18636d' : '#0f4754',
      transparent: true,
      opacity: 0.08 + ((h >>> 4) % 9) * 0.012,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    const sprite = new THREE.Sprite(mat);
    sprite.position.set(r * Math.sin(phi) * Math.cos(theta), r * Math.cos(phi) * 0.8, r * Math.sin(phi) * Math.sin(theta));
    const scale = boundsRadius * (0.28 + ((h >>> 8) % 35) / 100);
    sprite.scale.set(scale, scale, 1);
    scene.add(sprite);
  }

  // Resting faint out-of-focus background neurons when full memory context exists
  if (extraPositions.length > 0) {
    const coords = new Float32Array(extraPositions.length * 3);
    extraPositions.forEach((pos, idx) => {
      coords[idx * 3] = pos[0];
      coords[idx * 3 + 1] = pos[1];
      coords[idx * 3 + 2] = pos[2];
    });
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(coords, 3));
    const mat = new THREE.PointsMaterial({
      map: glowTexture,
      color: '#1b6472',
      size: 1.45,
      sizeAttenuation: true,
      transparent: true,
      opacity: 0.24,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    scene.add(new THREE.Points(geo, mat));
  }
}

export function buildAxonCurve(src: THREE.Vector3, tgt: THREE.Vector3, seedKey: string): THREE.CatmullRomCurve3 {
  const h = stableHash(seedKey);
  const delta = tgt.clone().sub(src);
  const len = delta.length();
  const dir = len > 0.05 ? delta.clone().normalize() : new THREE.Vector3(1, 0, 0);
  const arbitrary = Math.abs(dir.y) < 0.82 ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(1, 0, 0);
  const sideA = new THREE.Vector3(
    dir.y * arbitrary.z - dir.z * arbitrary.y,
    dir.z * arbitrary.x - dir.x * arbitrary.z,
    dir.x * arbitrary.y - dir.y * arbitrary.x,
  ).normalize();
  const sideB = new THREE.Vector3(
    dir.y * sideA.z - dir.z * sideA.y,
    dir.z * sideA.x - dir.x * sideA.z,
    dir.x * sideA.y - dir.y * sideA.x,
  ).normalize();

  const swayA = (((h % 200) / 100) - 1) * Math.min(2.2, len * 0.14);
  const swayB = ((((h >>> 8) % 200) / 100) - 1) * Math.min(1.8, len * 0.11);
  const p1 = src.clone().lerp(tgt, 0.34).addScaledVector(sideA, swayA).addScaledVector(sideB, swayB * 0.6);
  const p2 = src.clone().lerp(tgt, 0.67).addScaledVector(sideA, -swayA * 0.65).addScaledVector(sideB, swayB);
  return new THREE.CatmullRomCurve3([src.clone(), p1, p2, tgt.clone()], false, 'catmullrom', 0.5);
}

export function createLocalDendriteGeometry(seed = 0): THREE.BufferGeometry {
  const positions: number[] = [];
  const colors: number[] = [];
  const rootColor = new THREE.Color('#ffffff');
  const tipColor = new THREE.Color('#134652');
  const branchCount = 6;
  const segmentsPerBranch = 4;

  for (let b = 0; b < branchCount; b++) {
    const h = stableHash(`local_d_${seed}_${b}`);
    const theta = ((h % 360) * Math.PI) / 180;
    const phi = Math.acos(1 - (2 * ((b + 0.5) / branchCount)));
    const dir = new THREE.Vector3(
      Math.sin(phi) * Math.cos(theta),
      Math.cos(phi) * 0.9,
      Math.sin(phi) * Math.sin(theta),
    ).normalize();
    const bend = new THREE.Vector3(
      (((h >>> 6) % 100) - 50) / 85,
      (((h >>> 12) % 100) - 50) / 85,
      (((h >>> 18) % 100) - 50) / 85,
    );
    const len = 1.55 + ((h >>> 22) % 120) / 100;
    const start = dir.clone().multiplyScalar(0.45);
    const mid = dir.clone().multiplyScalar(len * 0.6).add(bend.clone().multiplyScalar(0.5));
    const end = dir.clone().multiplyScalar(len).add(bend);
    const curve = new THREE.CatmullRomCurve3([start, mid, end]);
    const pts = curve.getPoints(segmentsPerBranch);
    for (let s = 0; s < pts.length - 1; s++) {
      const c0 = rootColor.clone().lerp(tipColor, s / segmentsPerBranch);
      const c1 = rootColor.clone().lerp(tipColor, (s + 1) / segmentsPerBranch);
      positions.push(pts[s].x, pts[s].y, pts[s].z, pts[s + 1].x, pts[s + 1].y, pts[s + 1].z);
      colors.push(c0.r, c0.g, c0.b, c1.r, c1.g, c1.b);
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
  return geo;
}

export function buildDendriteWebGeometry(
  somas: Array<{ id: string; position: THREE.Vector3; scale: number; color: string }>,
): THREE.BufferGeometry | null {
  if (somas.length === 0) return null;
  const positions: number[] = [];
  const colors: number[] = [];
  const segmentsPerBranch = 4;

  for (const soma of somas) {
    const baseHash = stableHash(soma.id);
    const rootColor = new THREE.Color(soma.color);
    const tipColor = new THREE.Color('#092933');
    const branchCount = 5;

    for (let b = 0; b < branchCount; b++) {
      const h = stableHash(`${soma.id}_d_${b}_${baseHash}`);
      const theta = ((h % 360) * Math.PI) / 180;
      const phi = Math.acos(1 - (2 * ((b + 0.5) / branchCount)));
      const dir = new THREE.Vector3(
        Math.sin(phi) * Math.cos(theta),
        Math.cos(phi) * 0.88,
        Math.sin(phi) * Math.sin(theta),
      ).normalize();

      const bend = new THREE.Vector3(
        (((h >>> 6) % 100) - 50) / 90,
        (((h >>> 12) % 100) - 50) / 90,
        (((h >>> 18) % 100) - 50) / 90,
      );
      const length = (1.65 + ((h >>> 22) % 140) / 100) * Math.max(0.85, soma.scale);
      const start = soma.position.clone().addScaledVector(dir, soma.scale * 0.48);
      const mid = soma.position.clone().addScaledVector(dir, length * 0.62).add(bend.clone().multiplyScalar(0.55));
      const end = soma.position.clone().addScaledVector(dir, length).add(bend);

      const curve = new THREE.CatmullRomCurve3([start, mid, end]);
      const pts = curve.getPoints(segmentsPerBranch);
      for (let s = 0; s < pts.length - 1; s++) {
        const c0 = rootColor.clone().lerp(tipColor, s / segmentsPerBranch);
        const c1 = rootColor.clone().lerp(tipColor, (s + 1) / segmentsPerBranch);
        positions.push(pts[s].x, pts[s].y, pts[s].z, pts[s + 1].x, pts[s + 1].y, pts[s + 1].z);
        colors.push(c0.r, c0.g, c0.b, c1.r, c1.g, c1.b);
      }

      // Delicate secondary fork halfway along major dendrites
      if (b % 2 === 0) {
        const forkStart = pts[2];
        const forkDir = dir
          .clone()
          .add(new THREE.Vector3(bend.z * 0.9, bend.x * 0.7, -bend.y * 0.9))
          .normalize();
        const forkEnd = forkStart.clone().addScaledVector(forkDir, length * 0.45);
        const cStart = rootColor.clone().lerp(tipColor, 0.55);
        positions.push(forkStart.x, forkStart.y, forkStart.z, forkEnd.x, forkEnd.y, forkEnd.z);
        colors.push(cStart.r, cStart.g, cStart.b, tipColor.r, tipColor.g, tipColor.b);
      }
    }
  }

  if (positions.length === 0) return null;
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
  return geo;
}

export function disposeSceneResources(scene: THREE.Scene, textures: THREE.Texture[]): void {
  const geometries = new Set<THREE.BufferGeometry>();
  const materials = new Set<THREE.Material>();
  scene.traverse((obj) => {
    const item = obj as { geometry?: THREE.BufferGeometry; material?: THREE.Material | THREE.Material[] };
    if (item.geometry) geometries.add(item.geometry);
    if (item.material) {
      if (Array.isArray(item.material)) item.material.forEach((m) => materials.add(m));
      else materials.add(item.material);
    }
  });
  geometries.forEach((g) => g.dispose());
  materials.forEach((m) => m.dispose());
  textures.forEach((t) => t.dispose());
}
