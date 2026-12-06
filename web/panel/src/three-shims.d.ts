declare module 'three' {
  export const AdditiveBlending: number;
  export const NormalBlending: number;
  export const FrontSide: number;
  export const BackSide: number;
  export const DoubleSide: number;
  export const SRGBColorSpace: string;
  export const ACESFilmicToneMapping: number;

  export class Color {
    r: number;
    g: number;
    b: number;
    constructor(color?: string | number);
    set(color: string | number): this;
    clone(): Color;
    lerp(color: Color, alpha: number): this;
    copy(color: Color): this;
  }

  export class Vector2 {
    x: number;
    y: number;
    constructor(x?: number, y?: number);
    set(x: number, y: number): this;
  }

  export class Vector3 {
    x: number;
    y: number;
    z: number;
    constructor(x?: number, y?: number, z?: number);
    set(x: number, y: number, z: number): this;
    copy(v: Vector3): this;
    clone(): Vector3;
    add(v: Vector3): this;
    sub(v: Vector3): this;
    subVectors(a: Vector3, b: Vector3): this;
    addScaledVector(v: Vector3, s: number): this;
    multiplyScalar(s: number): this;
    normalize(): this;
    length(): number;
    distanceTo(v: Vector3): number;
    lerp(v: Vector3, alpha: number): this;
    lerpVectors(a: Vector3, b: Vector3, alpha: number): this;
    project(camera: Camera): this;
  }

  export class Object3D {
    position: Vector3;
    scale: Vector3;
    rotation: { x: number; y: number; z: number; set(x: number, y: number, z: number): void };
    visible: boolean;
    userData: Record<string, unknown>;
    children: Object3D[];
    add(...objects: Object3D[]): this;
    remove(...objects: Object3D[]): this;
    lookAt(x: number | Vector3, y?: number, z?: number): void;
    traverse(callback: (object: Object3D) => void): void;
  }

  export class Scene extends Object3D {
    background: Color | null;
    fog: FogExp2 | null;
  }

  export class Group extends Object3D {}

  export class FogExp2 {
    color: Color;
    density: number;
    constructor(color: string | number, density?: number);
  }

  export class Camera extends Object3D {
    updateMatrixWorld(): void;
  }

  export class PerspectiveCamera extends Camera {
    fov: number;
    aspect: number;
    near: number;
    far: number;
    constructor(fov?: number, aspect?: number, near?: number, far?: number);
    updateProjectionMatrix(): void;
  }

  export class AmbientLight extends Object3D {
    constructor(color?: string | number, intensity?: number);
  }

  export class PointLight extends Object3D {
    constructor(color?: string | number, intensity?: number, distance?: number);
  }

  export class BufferAttribute {
    needsUpdate: boolean;
    count: number;
    array: Float32Array;
    constructor(array: Float32Array, itemSize: number);
    setXYZ(index: number, x: number, y: number, z: number): this;
  }

  export class Float32BufferAttribute extends BufferAttribute {
    constructor(array: number[] | Float32Array, itemSize: number);
  }

  export class BufferGeometry {
    attributes: Record<string, BufferAttribute>;
    setFromPoints(points: Vector3[]): this;
    setAttribute(name: string, attribute: BufferAttribute): this;
    computeVertexNormals(): void;
    dispose(): void;
  }

  export class PlaneGeometry extends BufferGeometry {
    constructor(width?: number, height?: number, widthSegments?: number, heightSegments?: number);
  }

  export class SphereGeometry extends BufferGeometry {
    constructor(radius?: number, widthSegments?: number, heightSegments?: number);
  }

  export class OctahedronGeometry extends BufferGeometry {
    constructor(radius?: number, detail?: number);
  }

  export class IcosahedronGeometry extends BufferGeometry {
    constructor(radius?: number, detail?: number);
  }

  export class DodecahedronGeometry extends BufferGeometry {
    constructor(radius?: number, detail?: number);
  }

  export class RingGeometry extends BufferGeometry {
    constructor(innerRadius?: number, outerRadius?: number, thetaSegments?: number);
  }

  export class TorusGeometry extends BufferGeometry {
    constructor(radius?: number, tube?: number, radialSegments?: number, tubularSegments?: number);
  }

  export class TubeGeometry extends BufferGeometry {
    constructor(
      path: Curve<Vector3>,
      tubularSegments?: number,
      radius?: number,
      radialSegments?: number,
      closed?: boolean,
    );
  }

  export class Curve<T> {
    getPoint(t: number, optionalTarget?: T): T;
    getPoints(divisions?: number): T[];
  }

  export class QuadraticBezierCurve3 extends Curve<Vector3> {
    v0: Vector3;
    v1: Vector3;
    v2: Vector3;
    constructor(v0?: Vector3, v1?: Vector3, v2?: Vector3);
  }

  export class CatmullRomCurve3 extends Curve<Vector3> {
    points: Vector3[];
    constructor(points?: Vector3[], closed?: boolean, curveType?: string, tension?: number);
  }

  export class Texture {
    needsUpdate: boolean;
    colorSpace: string;
    dispose(): void;
  }

  export class CanvasTexture extends Texture {
    constructor(canvas: HTMLCanvasElement);
  }

  export class Material {
    opacity: number;
    transparent: boolean;
    depthWrite: boolean;
    blending: number;
    dispose(): void;
  }

  export class MeshBasicMaterial extends Material {
    color: Color;
    side: number;
    constructor(params?: {
      color?: string | number;
      transparent?: boolean;
      opacity?: number;
      side?: number;
      depthWrite?: boolean;
      blending?: number;
    });
  }

  export class MeshStandardMaterial extends Material {
    color: Color;
    emissive: Color;
    emissiveIntensity: number;
    roughness: number;
    metalness: number;
    constructor(params?: {
      color?: string | number | Color;
      emissive?: string | number | Color;
      emissiveIntensity?: number;
      roughness?: number;
      metalness?: number;
      transparent?: boolean;
      opacity?: number;
    });
  }

  export class PointsMaterial extends Material {
    color: Color;
    map: Texture | null;
    size: number;
    sizeAttenuation: boolean;
    vertexColors: boolean;
    constructor(params?: {
      map?: Texture | null;
      color?: string | number;
      size?: number;
      sizeAttenuation?: boolean;
      transparent?: boolean;
      opacity?: number;
      depthWrite?: boolean;
      blending?: number;
    });
  }

  export class SpriteMaterial extends Material {
    color: Color;
    map: Texture | null;
    constructor(params?: {
      map?: Texture | null;
      color?: string | number;
      transparent?: boolean;
      opacity?: number;
      depthWrite?: boolean;
      blending?: number;
    });
  }

  export class LineBasicMaterial extends Material {
    color: Color;
    vertexColors: boolean;
    constructor(params?: {
      color?: string | number;
      transparent?: boolean;
      opacity?: number;
      blending?: number;
      depthWrite?: boolean;
      vertexColors?: boolean;
    });
  }

  export interface ShaderUniform<T = unknown> {
    value: T;
  }

  export class ShaderMaterial extends Material {
    uniforms: Record<string, ShaderUniform>;
    side: number;
    constructor(params?: {
      uniforms?: Record<string, ShaderUniform>;
      vertexShader?: string;
      fragmentShader?: string;
      transparent?: boolean;
      depthWrite?: boolean;
      blending?: number;
      side?: number;
    });
  }

  export class Mesh extends Object3D {
    geometry: BufferGeometry;
    material: Material | Material[];
    constructor(geometry?: BufferGeometry, material?: Material);
  }

  export class Points extends Object3D {
    geometry: BufferGeometry;
    material: Material;
    constructor(geometry?: BufferGeometry, material?: Material);
  }

  export class Sprite extends Object3D {
    material: SpriteMaterial;
    constructor(material?: SpriteMaterial);
  }

  export class Line extends Object3D {
    geometry: BufferGeometry;
    material: Material;
    constructor(geometry?: BufferGeometry, material?: Material);
  }

  export class LineSegments extends Object3D {
    geometry: BufferGeometry;
    material: Material;
    constructor(geometry?: BufferGeometry, material?: Material);
  }

  export class LineLoop extends Object3D {
    geometry: BufferGeometry;
    material: Material;
    constructor(geometry?: BufferGeometry, material?: Material);
  }

  export interface Intersection {
    distance: number;
    point: Vector3;
    object: Object3D;
  }

  export class Raycaster {
    params: { Points?: { threshold: number } };
    setFromCamera(coords: Vector2, camera: Camera): void;
    intersectObjects(objects: Object3D[], recursive?: boolean): Intersection[];
  }

  export class WebGLRenderer {
    domElement: HTMLCanvasElement;
    outputColorSpace: string;
    toneMapping: number;
    toneMappingExposure: number;
    constructor(params?: {
      antialias?: boolean;
      alpha?: boolean;
      powerPreference?: string;
      preserveDrawingBuffer?: boolean;
    });
    setPixelRatio(value: number): void;
    setSize(width: number, height: number, updateStyle?: boolean): void;
    render(scene: Scene, camera: Camera): void;
    dispose(): void;
    forceContextLoss(): void;
  }
}

declare module 'three/addons/controls/OrbitControls.js' {
  import type { Camera } from 'three';

  export class OrbitControls {
    target: import('three').Vector3;
    enableDamping: boolean;
    dampingFactor: number;
    enablePan: boolean;
    screenSpacePanning: boolean;
    autoRotate: boolean;
    autoRotateSpeed: number;
    minDistance: number;
    maxDistance: number;
    rotateSpeed: number;
    zoomSpeed: number;
    constructor(object: Camera, domElement: HTMLElement);
    update(): boolean;
    addEventListener(type: string, listener: () => void): void;
    removeEventListener(type: string, listener: () => void): void;
    dispose(): void;
  }
}

declare module 'three/addons/postprocessing/EffectComposer.js' {
  import type { WebGLRenderer } from 'three';

  export class EffectComposer {
    constructor(renderer: WebGLRenderer);
    addPass(pass: unknown): void;
    setPixelRatio(pixelRatio: number): void;
    setSize(width: number, height: number): void;
    render(deltaTime?: number): void;
    dispose(): void;
  }
}

declare module 'three/addons/postprocessing/RenderPass.js' {
  import type { Camera, Scene } from 'three';

  export class RenderPass {
    constructor(scene: Scene, camera: Camera);
  }
}

declare module 'three/addons/postprocessing/UnrealBloomPass.js' {
  import type { Vector2 } from 'three';

  export class UnrealBloomPass {
    strength: number;
    radius: number;
    threshold: number;
    constructor(resolution: Vector2, strength?: number, radius?: number, threshold?: number);
    setSize(width: number, height: number): void;
    dispose(): void;
  }
}

declare module 'three/addons/postprocessing/OutputPass.js' {
  export class OutputPass {
    constructor();
    dispose(): void;
  }
}
