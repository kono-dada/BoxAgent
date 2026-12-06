import { t } from '../i18n';
import { useEffect, useImperativeHandle, useRef, useState, forwardRef } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import type { ActivationEdge, ActivationNode, MemoryActivation, MemoryNode } from '../types';
import { computeActivationLayout } from './layout';
import { isRescuedSupportNode } from './model';
import {
  addBioMicroscopyBackdrop,
  buildAxonCurve,
  createBloomComposer,
  createFresnelMembraneMaterial,
  createGlowTexture,
  createLocalDendriteGeometry,
  createNebulaTexture,
  createRippleTexture,
  createSomaGeometry,
  disposeSceneResources,
  type FresnelMembraneMaterial,
} from './sceneUtils';
import { evaluateActivationFrame, totalTimelineDurationMs, type ActivationStage } from './timeline';

export interface ActivationCanvasHandle {
  resetView: () => void;
  focusNode: (nodeId: string) => void;
  projectNodeScreenPosition: (nodeId: string) => { x: number; y: number; visible: boolean } | null;
}

interface ActivationCanvasProps {
  activation: MemoryActivation;
  backgroundNodes: MemoryNode[];
  stages: ActivationStage[];
  selectedId: string | null;
  playNonce: number;
  scrubElapsedMs: number | null;
  paused: boolean;
  onSelect: (nodeId: string | null) => void;
  onStageChange: (stageIndex: number, finished: boolean) => void;
}

interface BioNeuronVisual {
  group: THREE.Group;
  soma: THREE.Mesh;
  somaMat: FresnelMembraneMaterial;
  nucleus: THREE.Mesh;
  nucleusMat: THREE.MeshStandardMaterial;
  dendriteMat: THREE.LineBasicMaterial;
  glow: THREE.Sprite;
  glowMat: THREE.SpriteMaterial;
  halo: THREE.Sprite;
  haloMat: THREE.SpriteMaterial;
  pulseRing: THREE.Mesh;
  pulseMat: THREE.MeshBasicMaterial;
  selectRing: THREE.Mesh;
  baseScale: number;
  phase: number;
  position: THREE.Vector3;
  node: ActivationNode;
}

interface BioEdgeVisual {
  edge: ActivationEdge;
  curve: THREE.CatmullRomCurve3;
  tube: THREE.Mesh;
  tubeMat: THREE.MeshBasicMaterial;
  impulseHead: THREE.Sprite;
  impulseHeadMat: THREE.SpriteMaterial;
  impulseTail: THREE.Sprite;
  impulseTailMat: THREE.SpriteMaterial;
}

interface ScreenPin {
  id: string;
  label: string;
  tone: 'hover' | 'selected' | 'rescued';
  x: number;
  y: number;
}

const ROLE_COLORS = {
  seed: new THREE.Color('#48eeff'),
  hop: new THREE.Color('#39d6d0'),
  topk: new THREE.Color('#3ef0b4'),
  support: new THREE.Color('#ffbe55'),
  rescued: new THREE.Color('#ffa834'),
  dim: new THREE.Color('#174854'),
};

const RELATION_COLORS: Record<string, string> = {
  semantic: '#3ee8b5',
  entity: '#64e3d4',
  temporal: '#48eeff',
  causal: '#ffbe55',
};

export const ActivationCanvas = forwardRef<ActivationCanvasHandle, ActivationCanvasProps>(
  function ActivationCanvas(
    {
      activation,
      backgroundNodes,
      stages,
      selectedId,
      playNonce,
      scrubElapsedMs,
      paused,
      onSelect,
      onStageChange,
    },
    ref,
  ) {
    const hostRef = useRef<HTMLDivElement>(null);
    const [hovered, setHovered] = useState<{ node: ActivationNode; x: number; y: number } | null>(null);
    const [pins, setPins] = useState<ScreenPin[]>([]);
    const [playCount, setPlayCount] = useState(0);

    const onSelectRef = useRef(onSelect);
    const onStageChangeRef = useRef(onStageChange);
    onSelectRef.current = onSelect;
    onStageChangeRef.current = onStageChange;

    const sceneStateRef = useRef<{
      camera: THREE.PerspectiveCamera;
      controls: OrbitControls;
      nodeMap: Map<string, BioNeuronVisual>;
      boundsRadius: number;
      requestRender: () => void;
      tweenTarget: THREE.Vector3 | null;
      tweenCameraPos: THREE.Vector3 | null;
      elapsedMs: number;
      scrubElapsedMs: number | null;
      finished: boolean;
      paused: boolean;
      selectedId: string | null;
      hoveredId: string | null;
    } | null>(null);

    useImperativeHandle(
      ref,
      () => ({
        resetView() {
          const state = sceneStateRef.current;
          if (!state) return;
          const dist = Math.max(25, state.boundsRadius * 2.1);
          state.tweenTarget = new THREE.Vector3(0, 0, 0);
          state.tweenCameraPos = new THREE.Vector3(dist * 0.25, dist * 0.24, dist);
          state.requestRender();
        },
        focusNode(nodeId: string) {
          const state = sceneStateRef.current;
          const visual = state?.nodeMap.get(nodeId);
          if (!state || !visual) return;
          const offset = state.camera.position.clone().sub(state.controls.target);
          const dist = Math.max(10, Math.min(22, offset.length() || 16));
          const dir =
            visual.position.length() > 0.5
              ? visual.position.clone().normalize()
              : new THREE.Vector3(0, 0.2, 1).normalize();
          state.tweenTarget = visual.position.clone();
          state.tweenCameraPos = visual.position.clone().addScaledVector(dir, dist).add(new THREE.Vector3(0, 2.2, 0));
          state.requestRender();
        },
        projectNodeScreenPosition(nodeId: string) {
          const state = sceneStateRef.current;
          const host = hostRef.current;
          const visual = state?.nodeMap.get(nodeId);
          if (!state || !host || !visual) return null;
          state.camera.updateMatrixWorld();
          const projected = visual.position.clone().project(state.camera);
          const width = host.clientWidth;
          const height = host.clientHeight;
          const visible = projected.z >= -1 && projected.z <= 1;
          return {
            x: (projected.x * 0.5 + 0.5) * width,
            y: (-projected.y * 0.5 + 0.5) * height,
            visible,
          };
        },
      }),
      [],
    );

    useEffect(() => {
      const container = hostRef.current;
      if (!container) return;

      const renderer = new THREE.WebGLRenderer({
        antialias: true,
        alpha: false,
        powerPreference: 'high-performance',
        preserveDrawingBuffer: true,
      });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      const initW = Math.max(1, container.clientWidth);
      const initH = Math.max(1, container.clientHeight);
      renderer.setSize(initW, initH);
      renderer.domElement.style.display = 'block';
      renderer.domElement.style.width = '100%';
      renderer.domElement.style.height = '100%';
      container.appendChild(renderer.domElement);

      const scene = new THREE.Scene();
      const layout = computeActivationLayout(activation, backgroundNodes);
      const initialDist = Math.max(25, layout.boundsRadius * 2.1);
      const camera = new THREE.PerspectiveCamera(44, initW / initH, 0.2, 240);
      camera.position.set(initialDist * 0.25, initialDist * 0.24, initialDist);

      const composer = createBloomComposer(renderer, scene, camera, initW, initH, {
        strength: 0.38,
        radius: 0.36,
        threshold: 0.44,
      });

      const controls = new OrbitControls(camera, renderer.domElement);
      controls.enableDamping = true;
      controls.dampingFactor = 0.08;
      controls.enablePan = true;
      controls.screenSpacePanning = true;
      controls.autoRotate = !paused && scrubElapsedMs === null;
      controls.autoRotateSpeed = 0.32;
      controls.minDistance = 6;
      controls.maxDistance = Math.max(65, layout.boundsRadius * 3.4);
      controls.rotateSpeed = 0.72;
      controls.zoomSpeed = 0.9;
      controls.update();

      scene.add(new THREE.AmbientLight('#8ed8e6', 0.85));
      const keyLight = new THREE.PointLight('#52ebff', 1.45, 120);
      keyLight.position.set(14, 20, 24);
      scene.add(keyLight);
      const fillLight = new THREE.PointLight('#ffbe55', 1.1, 120);
      fillLight.position.set(-18, -12, -16);
      scene.add(fillLight);

      const glowTexture = createGlowTexture();
      const nebulaTexture = createNebulaTexture();
      const rippleTexture = createRippleTexture();
      addBioMicroscopyBackdrop(
        scene,
        glowTexture,
        nebulaTexture,
        layout.boundsRadius,
        layout.ambientPositions.map((entry) => entry.position),
      );

      const somaGeos = [createSomaGeometry(0.56, 2), createSomaGeometry(0.56, 5)];
      const dendriteGeos = [createLocalDendriteGeometry(1), createLocalDendriteGeometry(3)];
      const nucleusGeo = new THREE.SphereGeometry(0.22, 18, 14);
      const pulseGeo = new THREE.RingGeometry(0.54, 0.68, 32);
      const selectGeo = new THREE.TorusGeometry(0.76, 0.042, 10, 32);
      const selectMat = new THREE.MeshBasicMaterial({
        color: '#ffffff',
        transparent: true,
        opacity: 0.95,
        depthWrite: false,
      });

      const nodeMap = new Map<string, BioNeuronVisual>();
      const pickables: THREE.Mesh[] = [];

      activation.nodes.forEach((node, idx) => {
        const vec = layout.positions.get(node.id) ?? [0, 0, 0];
        const position = new THREE.Vector3(vec[0], vec[1], vec[2]);
        const group = new THREE.Group();
        group.position.copy(position);

        const initialColor = isRescuedSupportNode(node) ? '#ffa834' : '#48eeff';
        const somaMat = createFresnelMembraneMaterial(initialColor, 0.92, 0.72);
        const soma = new THREE.Mesh(somaGeos[idx % somaGeos.length], somaMat);
        soma.rotation.set((idx * 0.6) % Math.PI, (idx * 1.3) % Math.PI, 0);
        soma.userData = { nodeId: node.id };
        pickables.push(soma);

        const dendriteMat = new THREE.LineBasicMaterial({
          color: initialColor,
          vertexColors: true,
          transparent: true,
          opacity: 0.44,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const dendrites = new THREE.LineSegments(dendriteGeos[idx % dendriteGeos.length], dendriteMat);
        dendrites.rotation.set((idx * 0.9) % Math.PI, (idx * 1.7) % Math.PI, (idx * 0.4) % Math.PI);

        const nucleusMat = new THREE.MeshStandardMaterial({
          color: initialColor,
          emissive: initialColor,
          emissiveIntensity: 0.95,
          roughness: 0.25,
          metalness: 0.08,
          transparent: true,
          opacity: 0.96,
        });
        const nucleus = new THREE.Mesh(nucleusGeo, nucleusMat);

        const glowMat = new THREE.SpriteMaterial({
          map: glowTexture,
          color: initialColor,
          transparent: true,
          opacity: 0.24,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const glow = new THREE.Sprite(glowMat);
        glow.scale.set(1.75, 1.75, 1);

        const haloMat = new THREE.SpriteMaterial({
          map: rippleTexture,
          color: '#ffbe55',
          transparent: true,
          opacity: 0.6,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const halo = new THREE.Sprite(haloMat);
        halo.scale.set(2.5, 2.5, 1);
        halo.visible = false;

        const pulseMat = new THREE.MeshBasicMaterial({
          color: '#ffffff',
          transparent: true,
          opacity: 0,
          side: THREE.DoubleSide,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const pulseRing = new THREE.Mesh(pulseGeo, pulseMat);
        pulseRing.visible = false;

        const selectRing = new THREE.Mesh(selectGeo, selectMat);
        selectRing.visible = false;

        group.add(dendrites, nucleus, soma, glow, halo, pulseRing, selectRing);
        scene.add(group);

        const scoreBoost = node.score !== null ? 0.86 + Math.min(0.4, Math.max(0, node.score) * 0.5) : 0.94;
        const baseScale = node.is_seed ? Math.max(1.04, scoreBoost) : scoreBoost;
        nodeMap.set(node.id, {
          group,
          soma,
          somaMat,
          nucleus,
          nucleusMat,
          dendriteMat,
          glow,
          glowMat,
          halo,
          haloMat,
          pulseRing,
          pulseMat,
          selectRing,
          baseScale,
          phase: (idx * 0.67) % (Math.PI * 2),
          position,
          node,
        });
      });

      // Synaptic axons: ONLY actually traversed edges (empty on direct hit)
      const edgeVisuals: BioEdgeVisual[] = [];
      for (const edge of activation.edges) {
        const src = nodeMap.get(edge.source);
        const tgt = nodeMap.get(edge.target);
        if (!src || !tgt) continue;
        const curve = buildAxonCurve(src.position, tgt.position, edge.id);
        const tubeGeo = new THREE.TubeGeometry(curve, 22, 0.048, 6, false);
        const colorHex = RELATION_COLORS[edge.relation] || '#48eeff';
        const tubeMat = new THREE.MeshBasicMaterial({
          color: colorHex,
          transparent: true,
          opacity: 0,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const tube = new THREE.Mesh(tubeGeo, tubeMat);
        tube.visible = false;

        const impulseHeadMat = new THREE.SpriteMaterial({
          map: glowTexture,
          color: '#ffffff',
          transparent: true,
          opacity: 0,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const impulseHead = new THREE.Sprite(impulseHeadMat);
        impulseHead.scale.set(1.15, 1.15, 1);
        impulseHead.visible = false;

        const impulseTailMat = new THREE.SpriteMaterial({
          map: glowTexture,
          color: colorHex,
          transparent: true,
          opacity: 0,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const impulseTail = new THREE.Sprite(impulseTailMat);
        impulseTail.scale.set(1.75, 1.75, 1);
        impulseTail.visible = false;

        scene.add(tube, impulseTail, impulseHead);
        edgeVisuals.push({ edge, curve, tube, tubeMat, impulseHead, impulseHeadMat, impulseTail, impulseTailMat });
      }

      const totalMs = totalTimelineDurationMs(stages);
      let rafId = 0;
      let lastTick = performance.now();
      let lastStageReported = -1;
      let lastFinishedReported = false;
      let lastPinSignature = '';

      const state = {
        camera,
        controls,
        nodeMap,
        boundsRadius: layout.boundsRadius,
        requestRender: () => {},
        tweenTarget: null as THREE.Vector3 | null,
        tweenCameraPos: null as THREE.Vector3 | null,
        elapsedMs: 0,
        scrubElapsedMs,
        finished: false,
        paused,
        selectedId,
        hoveredId: null as string | null,
      };
      sceneStateRef.current = state;
      const hostHandle = container as HTMLDivElement & {
        __projectNode?: (nodeId: string) => { x: number; y: number; visible: boolean } | null;
      };
      hostHandle.__projectNode = (nodeId: string) => {
        const visual = nodeMap.get(nodeId);
        if (!visual || !visual.group.visible) return null;
        camera.updateMatrixWorld();
        const projected = visual.position.clone().project(camera);
        const width = container.clientWidth;
        const height = container.clientHeight;
        return {
          x: (projected.x * 0.5 + 0.5) * width,
          y: (-projected.y * 0.5 + 0.5) * height,
          visible: projected.z >= -1 && projected.z <= 1,
        };
      };

      const updatePins = (stageKind: string) => {
        const nextPins: ScreenPin[] = [];
        const width = container.clientWidth;
        const height = container.clientHeight;
        if (width < 40 || height < 40) return;

        const candidateIds = new Set<string>();
        if (state.hoveredId && nodeMap.has(state.hoveredId)) candidateIds.add(state.hoveredId);
        if (state.selectedId && nodeMap.has(state.selectedId)) candidateIds.add(state.selectedId);
        if (stageKind === 'support' || stageKind === 'final') {
          let rescuedShown = 0;
          for (const visual of nodeMap.values()) {
            if (isRescuedSupportNode(visual.node) && rescuedShown < 2) {
              candidateIds.add(visual.node.id);
              rescuedShown++;
            }
          }
        }

        camera.updateMatrixWorld();
        for (const id of candidateIds) {
          const visual = nodeMap.get(id);
          if (!visual || !visual.group.visible) continue;
          const p = visual.position.clone().project(camera);
          if (p.z < -1 || p.z > 1) continue;
          const x = (p.x * 0.5 + 0.5) * width;
          let y = (-p.y * 0.5 + 0.5) * height;
          const maxPinX = width > 980 ? width - 342 : width - 20;
          if (x < 24 || x > maxPinX || y < 128 || y > height - 92) continue;
          while (nextPins.some((other) => Math.abs(other.x - x) < 122 && Math.abs(other.y - y) < 24)) {
            y += 26;
          }
          if (y > height - 92) y = Math.max(128, y - 52);
          const isRescued = isRescuedSupportNode(visual.node);
          const tag = visual.node.dia_id || visual.node.id.slice(0, 8);
          const tone: ScreenPin['tone'] =
            id === state.selectedId ? 'selected' : id === state.hoveredId ? 'hover' : 'rescued';
          const label = isRescued ? t('{0} · 补回 #{1}', tag, visual.node.graph_rank ?? '?') : tag;
          nextPins.push({ id, label, tone, x, y });
        }

        const sig = nextPins.map((p) => `${p.id}:${Math.round(p.x)}:${Math.round(p.y)}:${p.tone}`).join('|');
        if (sig !== lastPinSignature) {
          lastPinSignature = sig;
          setPins(nextPins);
        }
      };

      const renderCurrentFrame = (now: number) => {
        const dt = Math.min(64, Math.max(0, now - lastTick));
        lastTick = now;

        if (state.scrubElapsedMs !== null) {
          state.elapsedMs = Math.max(0, Math.min(totalMs, state.scrubElapsedMs));
        } else if (!state.paused && !state.finished) {
          state.elapsedMs = Math.min(totalMs, state.elapsedMs + dt);
        }

        const frame = evaluateActivationFrame(activation, stages, state.elapsedMs);
        state.finished = frame.finished;
        container.dataset.stage = frame.stage?.id ?? 'final';
        container.dataset.finished = String(frame.finished);

        if (frame.stageIndex !== lastStageReported || frame.finished !== lastFinishedReported) {
          lastStageReported = frame.stageIndex;
          lastFinishedReported = frame.finished;
          onStageChangeRef.current(frame.stageIndex, frame.finished);
        }

        const pulseClock = now * 0.0022;
        for (const [id, visual] of nodeMap.entries()) {
          const nf = frame.nodes.get(id);
          if (!nf || nf.role === 'hidden') {
            visual.group.visible = false;
            continue;
          }
          visual.group.visible = true;
          const color = ROLE_COLORS[nf.role];
          const isSelected = id === state.selectedId;
          const isHovered = id === state.hoveredId;
          const breath = 1 + Math.sin(pulseClock + visual.phase) * 0.035;
          const scale = visual.baseScale * nf.scaleBoost * breath * (isSelected ? 1.24 : isHovered ? 1.15 : 1);

          visual.soma.scale.set(scale, scale, scale);
          visual.somaMat.uniforms.uColor.value.copy(color);
          visual.somaMat.uniforms.uOpacity.value = nf.role === 'dim' ? 0.3 : 0.92;
          visual.somaMat.uniforms.uIntensity.value = nf.role === 'dim' ? 0.14 : 0.3 + nf.intensity * 0.95;

          visual.nucleus.scale.set(scale * 1.1, scale * 0.92, scale);
          visual.nucleusMat.color.copy(color);
          visual.nucleusMat.emissive.copy(color);
          visual.nucleusMat.emissiveIntensity = nf.role === 'dim' ? 0.2 : 0.35 + nf.intensity * 0.85;
          visual.nucleusMat.opacity = nf.role === 'dim' ? 0.28 : 0.96;

          visual.dendriteMat.color.copy(color);
          visual.dendriteMat.opacity = nf.role === 'dim' ? 0.14 : 0.42;

          visual.glowMat.color.copy(color);
          visual.glowMat.opacity = nf.role === 'dim' ? 0.04 : isSelected ? 0.62 : 0.12 + nf.intensity * 0.28;
          const glowSize = (1.42 + nf.intensity * 0.82) * scale;
          visual.glow.scale.set(glowSize, glowSize, 1);

          visual.halo.visible = nf.halo;
          if (nf.halo) {
            const wave = (pulseClock * 0.35 + visual.phase * 0.15) % 1;
            const haloScale = scale * (2.25 + wave * 1.1);
            visual.halo.scale.set(haloScale, haloScale, 1);
            visual.haloMat.color.copy(color);
            visual.haloMat.opacity = (0.36 + nf.intensity * 0.36) * (1 - wave * 0.55);
          }

          visual.pulseRing.visible = nf.pulse > 0.02;
          if (visual.pulseRing.visible) {
            visual.pulseMat.color.copy(color);
            visual.pulseMat.opacity = nf.pulse * 0.72;
            const pulseScale = scale * (1.15 + (1 - nf.pulse) * 1.65);
            visual.pulseRing.scale.set(pulseScale, pulseScale, 1);
            visual.pulseRing.lookAt(camera.position);
          }

          visual.selectRing.visible = isSelected;
          if (isSelected) {
            visual.selectRing.scale.set(scale * 1.12, scale * 1.12, scale * 1.12);
            visual.selectRing.lookAt(camera.position);
          }
        }

        for (const ev of edgeVisuals) {
          const ef = frame.edges.get(ev.edge.id);
          if (!ef || !ef.visible) {
            ev.tube.visible = false;
            ev.impulseHead.visible = false;
            ev.impulseTail.visible = false;
            continue;
          }
          ev.tube.visible = true;
          ev.tubeMat.opacity = ef.opacity;
          if (ef.traveling) {
            const tTail = Math.max(0, ef.progress - 0.045);
            ev.impulseHead.visible = true;
            ev.impulseHead.position.copy(ev.curve.getPoint(ef.progress));
            ev.impulseHeadMat.opacity = 0.96;
            ev.impulseTail.visible = true;
            ev.impulseTail.position.copy(ev.curve.getPoint(tTail));
            ev.impulseTailMat.opacity = 0.78;
          } else {
            ev.impulseHead.visible = false;
            ev.impulseTail.visible = false;
          }
        }

        let tweening = false;
        if (state.tweenTarget && state.tweenCameraPos) {
          controls.target.lerp(state.tweenTarget, 0.14);
          camera.position.lerp(state.tweenCameraPos, 0.14);
          if (
            controls.target.distanceTo(state.tweenTarget) < 0.06 &&
            camera.position.distanceTo(state.tweenCameraPos) < 0.08
          ) {
            controls.target.copy(state.tweenTarget);
            camera.position.copy(state.tweenCameraPos);
            state.tweenTarget = null;
            state.tweenCameraPos = null;
          } else {
            tweening = true;
          }
        }

        const activeTimeline = state.scrubElapsedMs === null && !state.paused && !state.finished;
        controls.autoRotate = activeTimeline && !userInteracted && !tweening;
        const moved = controls.update();
        composer.render();
        updatePins(frame.stage?.kind ?? 'final');

        if (pointerDragging || activeTimeline || moved || tweening) {
          rafId = requestAnimationFrame(renderCurrentFrame);
        } else {
          rafId = 0;
        }
      };

      const requestRender = () => {
        if (!rafId) {
          lastTick = performance.now();
          rafId = requestAnimationFrame(renderCurrentFrame);
        }
      };
      state.requestRender = requestRender;

      let userInteracted = false;
      let pointerDragging = false;
      const cancelAutoTween = () => {
        pointerDragging = true;
        state.tweenTarget = null;
        state.tweenCameraPos = null;
        userInteracted = true;
        controls.autoRotate = false;
        requestRender();
      };
      const onControlsEnd = () => {
        pointerDragging = false;
        requestRender();
      };
      const onWheel = () => {
        requestRender();
      };
      const onControlsChange = () => requestRender();
      controls.addEventListener('start', cancelAutoTween);
      controls.addEventListener('end', onControlsEnd);
      controls.addEventListener('change', onControlsChange);

      const raycaster = new THREE.Raycaster();
      const pointer = new THREE.Vector2();
      let downX = 0;
      let downY = 0;

      const pickNodeAt = (clientX: number, clientY: number): BioNeuronVisual | null => {
        const rect = renderer.domElement.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return null;
        pointer.set(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
        raycaster.setFromCamera(pointer, camera);
        const hits = raycaster.intersectObjects(pickables, false);
        for (const hit of hits) {
          const nodeId = hit.object.userData?.nodeId;
          if (typeof nodeId === 'string') {
            const visual = nodeMap.get(nodeId);
            if (visual && visual.group.visible) return visual;
          }
        }
        return null;
      };

      const onPointerDown = (e: PointerEvent) => {
        downX = e.clientX;
        downY = e.clientY;
      };
      const onPointerUp = (e: PointerEvent) => {
        pointerDragging = false;
        if (Math.hypot(e.clientX - downX, e.clientY - downY) > 5) return;
        const hit = pickNodeAt(e.clientX, e.clientY);
        onSelectRef.current(hit ? hit.node.id : null);
      };
      const onPointerMove = (e: PointerEvent) => {
        if (pointerDragging || e.buttons !== 0) {
          renderer.domElement.style.cursor = 'grabbing';
          requestRender();
          return;
        }
        const hit = pickNodeAt(e.clientX, e.clientY);
        const rect = container.getBoundingClientRect();
        renderer.domElement.style.cursor = hit ? 'pointer' : 'grab';
        const nextHoveredId = hit ? hit.node.id : null;
        if (nextHoveredId !== state.hoveredId) {
          state.hoveredId = nextHoveredId;
          requestRender();
        }
        if (hit) {
          setHovered({
            node: hit.node,
            x: e.clientX - rect.left,
            y: e.clientY - rect.top,
          });
        } else {
          setHovered(null);
        }
      };
      const onPointerLeave = () => {
        pointerDragging = false;
        if (state.hoveredId !== null) {
          state.hoveredId = null;
          requestRender();
        }
        setHovered(null);
      };

      renderer.domElement.addEventListener('pointerdown', onPointerDown);
      renderer.domElement.addEventListener('pointerup', onPointerUp);
      renderer.domElement.addEventListener('pointermove', onPointerMove);
      renderer.domElement.addEventListener('pointerleave', onPointerLeave);
      renderer.domElement.addEventListener('wheel', onWheel, { passive: true });

      const resizeObserver = new ResizeObserver(() => {
        const w = Math.max(1, container.clientWidth);
        const h = Math.max(1, container.clientHeight);
        const pr = Math.min(window.devicePixelRatio || 1, 2);
        camera.aspect = w / h;
        camera.updateProjectionMatrix();
        renderer.setSize(w, h);
        composer.setSize(w, h, pr);
        requestRender();
      });
      resizeObserver.observe(container);

      setPlayCount((c) => c + 1);
      renderCurrentFrame(performance.now());
      requestRender();

      return () => {
        if (rafId) cancelAnimationFrame(rafId);
        resizeObserver.disconnect();
        controls.removeEventListener('start', cancelAutoTween);
        controls.removeEventListener('end', onControlsEnd);
        controls.removeEventListener('change', onControlsChange);
        renderer.domElement.removeEventListener('pointerdown', onPointerDown);
        renderer.domElement.removeEventListener('pointerup', onPointerUp);
        renderer.domElement.removeEventListener('pointermove', onPointerMove);
        renderer.domElement.removeEventListener('pointerleave', onPointerLeave);
        renderer.domElement.removeEventListener('wheel', onWheel);
        controls.dispose();
        composer.dispose();
        disposeSceneResources(scene, [glowTexture, nebulaTexture, rippleTexture]);
        renderer.dispose();
        renderer.forceContextLoss();
        renderer.domElement.remove();
        delete hostHandle.__projectNode;
        sceneStateRef.current = null;
      };
      // Rebuild scene on a new activation_id or explicit replay.
    }, [activation.activation_id, playNonce]);

    useEffect(() => {
      const state = sceneStateRef.current;
      if (!state) return;
      state.selectedId = selectedId;
      state.paused = paused;
      state.scrubElapsedMs = scrubElapsedMs;
      if (scrubElapsedMs !== null) {
        state.elapsedMs = scrubElapsedMs;
        state.finished = scrubElapsedMs >= totalTimelineDurationMs(stages);
      } else {
        state.finished = state.elapsedMs >= totalTimelineDurationMs(stages);
      }
      state.requestRender();
    }, [selectedId, paused, scrubElapsedMs, stages]);

    return (
      <div
        ref={hostRef}
        className="activation-canvas"
        role="region"
        aria-label={t('检索激活三维神经视图，可拖动旋转、滚轮缩放、点击节点查看原话')}
        data-activation-id={activation.activation_id}
        data-play-count={playCount}
        data-node-count={activation.nodes.length}
        data-edge-count={activation.edges.length}
        tabIndex={0}
      >
        <div className="activation-pins" aria-hidden="true">
          {pins.map((pin) => (
            <span
              key={pin.id}
              className={`activation-pin is-${pin.tone}`}
              style={{ transform: `translate(${pin.x}px, ${pin.y}px)` }}
            >
              {pin.label}
            </span>
          ))}
        </div>
        {hovered && (
          <div
            className="activation-tooltip"
            style={{
              left: Math.min(Math.max(12, hovered.x + 14), 380),
              top: Math.max(12, hovered.y - 10),
            }}
          >
            <strong>
              {hovered.node.dia_id || hovered.node.id.slice(0, 10)}
              {hovered.node.graph_rank ? ` · #${hovered.node.graph_rank}` : ''}
            </strong>
            <span>{hovered.node.content.slice(0, 110)}</span>
          </div>
        )}
      </div>
    );
  },
);
