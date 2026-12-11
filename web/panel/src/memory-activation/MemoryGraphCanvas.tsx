import { t } from '../i18n';
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import type { MemoryEdge, MemoryNode } from '../types';
import { computeMemoryGraphLayout } from './graphLayout';
import {
  addBioMicroscopyBackdrop,
  buildAxonCurve,
  buildDendriteWebGeometry,
  createBloomComposer,
  createFresnelMembraneMaterial,
  createGlowTexture,
  createNebulaTexture,
  createRippleTexture,
  createSomaGeometry,
  disposeSceneResources,
  type FresnelMembraneMaterial,
} from './sceneUtils';

export interface MemoryGraphCanvasHandle {
  resetView: () => void;
  focusNode: (nodeId: string) => void;
  projectNodeScreenPosition: (nodeId: string) => { x: number; y: number; visible: boolean } | null;
}

interface MemoryGraphCanvasProps {
  nodes: MemoryNode[];
  edges: MemoryEdge[];
  selectedId: string | null;
  layout: 'force' | 'structure';
  autoOrbit: boolean;
  edgeLabels: boolean;
  relationNames: Record<string, string>;
  typeNames: Record<string, string>;
  onSelect: (nodeId: string | null) => void;
  onUserInteract?: () => void;
}

interface NeuronVisual {
  node: MemoryNode;
  degree: number;
  isHub: boolean;
  position: THREE.Vector3;
  baseColor: THREE.Color;
  dimColor: THREE.Color;
  baseScale: number;
  phase: number;
  soma: THREE.Mesh;
  somaMat: FresnelMembraneMaterial;
  nucleus: THREE.Mesh;
  nucleusMat: THREE.MeshStandardMaterial;
  glow: THREE.Sprite;
  glowMat: THREE.SpriteMaterial;
  ripple: THREE.Sprite;
  rippleMat: THREE.SpriteMaterial;
}

interface AxonStream {
  edge: MemoryEdge;
  curve: THREE.CatmullRomCurve3;
  mid: THREE.Vector3;
  color: string;
  tube: THREE.Mesh;
  tubeMat: THREE.MeshBasicMaterial;
  impulseHead: THREE.Sprite;
  impulseHeadMat: THREE.SpriteMaterial;
  impulseTail: THREE.Sprite;
  impulseTailMat: THREE.SpriteMaterial;
  phase: number;
  speed: number;
}

interface ScreenPin {
  id: string;
  label: string;
  tone: 'selected' | 'hover' | 'neighbor' | 'hub' | 'edge';
  x: number;
  y: number;
}

const NODE_COLORS: Record<string, string> = {
  EVENT: '#3ce6f5',
  EPISODE: '#4df0c8',
  NARRATIVE: '#ffc15e',
  ENTITY: '#4be39e',
  SESSION: '#9ee8f2',
};

const EDGE_COLORS: Record<string, string> = {
  TEMPORAL: '#3fd4f5',
  SEMANTIC: '#3ee8b5',
  CAUSAL: '#ffbe55',
  ENTITY: '#64e3d4',
};

const RESTING_TEAL = new THREE.Color('#164752');

function shortLabel(node: MemoryNode): string {
  const cleaned = (node.label || node.content || node.type || node.id).replace(/\s+/g, ' ').trim();
  return cleaned.length > 16 ? `${cleaned.slice(0, 16)}…` : cleaned;
}

export const MemoryGraphCanvas = forwardRef<MemoryGraphCanvasHandle, MemoryGraphCanvasProps>(
  function MemoryGraphCanvas(
    {
      nodes,
      edges,
      selectedId,
      layout,
      autoOrbit,
      edgeLabels,
      relationNames,
      typeNames,
      onSelect,
      onUserInteract,
    },
    ref,
  ) {
    const hostRef = useRef<HTMLDivElement>(null);
    const [pins, setPins] = useState<ScreenPin[]>([]);
    const [hovered, setHovered] = useState<{ node: MemoryNode; degree: number; x: number; y: number } | null>(null);

    const onSelectRef = useRef(onSelect);
    const onUserInteractRef = useRef(onUserInteract);
    const edgeLabelsRef = useRef(edgeLabels);
    const relationNamesRef = useRef(relationNames);
    onSelectRef.current = onSelect;
    onUserInteractRef.current = onUserInteract;
    edgeLabelsRef.current = edgeLabels;
    relationNamesRef.current = relationNames;

    const sceneRef = useRef<{
      camera: THREE.PerspectiveCamera;
      controls: OrbitControls;
      nodeMap: Map<string, NeuronVisual>;
      boundsRadius: number;
      requestRender: () => void;
      tweenTarget: THREE.Vector3 | null;
      tweenCameraPos: THREE.Vector3 | null;
      selectedId: string | null;
      hoveredId: string | null;
      autoOrbit: boolean;
      edgeLabels: boolean;
    } | null>(null);

    useImperativeHandle(
      ref,
      () => ({
        resetView() {
          const state = sceneRef.current;
          if (!state) return;
          const dist = Math.max(22, state.boundsRadius * 1.95);
          state.tweenTarget = new THREE.Vector3(0, 0, 0);
          state.tweenCameraPos = new THREE.Vector3(dist * 0.24, dist * 0.24, dist);
          state.requestRender();
        },
        focusNode(nodeId: string) {
          const state = sceneRef.current;
          const visual = state?.nodeMap.get(nodeId);
          if (!state || !visual) return;
          const dir =
            visual.position.length() > 0.4
              ? visual.position.clone().normalize()
              : new THREE.Vector3(0.2, 0.25, 1).normalize();
          const dist = Math.max(9.5, Math.min(18, state.boundsRadius * 0.72));
          state.tweenTarget = visual.position.clone();
          state.tweenCameraPos = visual.position.clone().addScaledVector(dir, dist).add(new THREE.Vector3(0, 1.8, 0));
          state.requestRender();
        },
        projectNodeScreenPosition(nodeId: string) {
          const state = sceneRef.current;
          const host = hostRef.current;
          const visual = state?.nodeMap.get(nodeId);
          if (!state || !host || !visual) return null;
          state.camera.updateMatrixWorld();
          const p = visual.position.clone().project(state.camera);
          return {
            x: (p.x * 0.5 + 0.5) * host.clientWidth,
            y: (-p.y * 0.5 + 0.5) * host.clientHeight,
            visible: p.z >= -1 && p.z <= 1,
          };
        },
      }),
      [],
    );

    const graphSignature = `${layout}::${nodes.map((n) => n.id).join('|')}::${edges.map((e) => e.id).join('|')}`;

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
      const computed = computeMemoryGraphLayout(nodes, edges, layout);
      const initialDist = Math.max(22, computed.boundsRadius * 1.95);
      const camera = new THREE.PerspectiveCamera(45, initW / initH, 0.2, 260);
      camera.position.set(initialDist * 0.24, initialDist * 0.24, initialDist);

      const composer = createBloomComposer(renderer, scene, camera, initW, initH, {
        strength: 0.48,
        radius: 0.42,
        threshold: 0.36,
      });

      const controls = new OrbitControls(camera, renderer.domElement);
      controls.enableDamping = true;
      controls.dampingFactor = 0.08;
      controls.enablePan = true;
      controls.screenSpacePanning = true;
      controls.autoRotate = autoOrbit;
      controls.autoRotateSpeed = 0.36;
      controls.minDistance = 5.5;
      controls.maxDistance = Math.max(70, computed.boundsRadius * 3.5);
      controls.rotateSpeed = 0.72;
      controls.zoomSpeed = 0.9;
      controls.update();

      scene.add(new THREE.AmbientLight('#8ed8e6', 0.85));
      const keyLight = new THREE.PointLight('#59e8ff', 1.5, 130);
      keyLight.position.set(18, 22, 26);
      scene.add(keyLight);
      const warmLight = new THREE.PointLight('#ffc05c', 1.05, 130);
      warmLight.position.set(-18, -14, -18);
      scene.add(warmLight);

      const glowTexture = createGlowTexture();
      const nebulaTexture = createNebulaTexture();
      const rippleTexture = createRippleTexture();
      addBioMicroscopyBackdrop(scene, glowTexture, nebulaTexture, computed.boundsRadius);

      // Translucent confocal stratum guides in structure mode
      if (layout === 'structure') {
        for (const ring of computed.layerRings) {
          const pts: THREE.Vector3[] = [];
          const segs = 72;
          for (let i = 0; i < segs; i++) {
            const a = (i / segs) * Math.PI * 2;
            pts.push(new THREE.Vector3(Math.cos(a) * ring.radius, ring.y, Math.sin(a) * ring.radius));
          }
          const geo = new THREE.BufferGeometry().setFromPoints(pts);
          const mat = new THREE.LineBasicMaterial({
            color: NODE_COLORS[ring.type] || '#3ce6f5',
            transparent: true,
            opacity: 0.2,
            depthWrite: false,
            blending: THREE.AdditiveBlending,
          });
          scene.add(new THREE.LineLoop(geo, mat));
        }
      }

      const somaGeos = [createSomaGeometry(0.62, 1), createSomaGeometry(0.62, 4)];
      const nucleusGeo = new THREE.SphereGeometry(0.24, 18, 14);

      const nodeMap = new Map<string, NeuronVisual>();
      const pickables: THREE.Mesh[] = [];
      const neighborLookup = new Map<string, Set<string>>();
      const dendriteInputs: Array<{ id: string; position: THREE.Vector3; scale: number; color: string }> = [];

      const topHubSet = new Set(
        nodes
          .slice()
          .sort((a, b) => (computed.degrees.get(b.id) ?? 0) - (computed.degrees.get(a.id) ?? 0))
          .slice(0, 5)
          .map((n) => n.id),
      );

      nodes.forEach((node, idx) => {
        neighborLookup.set(node.id, new Set<string>());
        const vec = computed.positions.get(node.id) ?? [0, 0, 0];
        const position = new THREE.Vector3(vec[0], vec[1], vec[2]);
        const hex = NODE_COLORS[node.type] || '#3ce6f5';
        const baseColor = new THREE.Color(hex);
        const degree = computed.degrees.get(node.id) ?? 0;
        const baseScale = Math.min(1.55, 0.85 + Math.sqrt(degree) * 0.16);
        const isHub = topHubSet.has(node.id);

        const somaMat = createFresnelMembraneMaterial(hex, 0.9, 0.65);
        const soma = new THREE.Mesh(somaGeos[idx % somaGeos.length], somaMat);
        soma.position.copy(position);
        soma.scale.set(baseScale, baseScale, baseScale);
        soma.rotation.set((idx * 0.7) % Math.PI, (idx * 1.1) % Math.PI, 0);
        soma.userData = { nodeId: node.id };
        pickables.push(soma);

        const nucleusMat = new THREE.MeshStandardMaterial({
          color: hex,
          emissive: hex,
          emissiveIntensity: 1.05,
          roughness: 0.25,
          metalness: 0.08,
          transparent: true,
          opacity: 0.96,
        });
        const nucleus = new THREE.Mesh(nucleusGeo, nucleusMat);
        nucleus.position.copy(position);
        nucleus.scale.set(baseScale * 1.12, baseScale * 0.92, baseScale);

        const glowMat = new THREE.SpriteMaterial({
          map: glowTexture,
          color: hex,
          transparent: true,
          opacity: 0.36,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const glow = new THREE.Sprite(glowMat);
        glow.position.copy(position);
        glow.scale.set(2.1 * baseScale, 2.1 * baseScale, 1);

        const rippleMat = new THREE.SpriteMaterial({
          map: rippleTexture,
          color: hex,
          transparent: true,
          opacity: isHub ? 0.3 : 0,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const ripple = new THREE.Sprite(rippleMat);
        ripple.position.copy(position);
        ripple.scale.set(3.2 * baseScale, 3.2 * baseScale, 1);
        ripple.visible = isHub;

        scene.add(nucleus, soma, glow, ripple);
        nodeMap.set(node.id, {
          node,
          degree,
          isHub,
          position,
          baseColor,
          dimColor: RESTING_TEAL.clone(),
          baseScale,
          phase: (idx * 0.73) % (Math.PI * 2),
          soma,
          somaMat,
          nucleus,
          nucleusMat,
          glow,
          glowMat,
          ripple,
          rippleMat,
        });

        dendriteInputs.push({ id: node.id, position, scale: baseScale, color: hex });
      });

      // Local curved dendritic hair web (1 draw call for all neurons)
      const dendriteGeo = buildDendriteWebGeometry(dendriteInputs);
      let dendriteMat: THREE.LineBasicMaterial | null = null;
      if (dendriteGeo) {
        dendriteMat = new THREE.LineBasicMaterial({
          vertexColors: true,
          transparent: true,
          opacity: 0.48,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        scene.add(new THREE.LineSegments(dendriteGeo, dendriteMat));
      }

      // Organic sinuous axonal pathways + active action potential streams
      const streamCurves: Array<{
        edge: MemoryEdge;
        curve: THREE.CatmullRomCurve3;
        mid: THREE.Vector3;
        color: string;
        score: number;
      }> = [];
      const linePositions: number[] = [];
      const lineColors: number[] = [];
      const segmentsPerCurve = 12;

      for (const edge of edges) {
        const src = nodeMap.get(edge.source);
        const tgt = nodeMap.get(edge.target);
        if (!src || !tgt) continue;
        neighborLookup.get(edge.source)?.add(edge.target);
        neighborLookup.get(edge.target)?.add(edge.source);

        const curve = buildAxonCurve(src.position, tgt.position, edge.id);
        const colorHex = EDGE_COLORS[edge.type] || '#3fd4f5';
        const col = new THREE.Color(colorHex);

        const pts = curve.getPoints(segmentsPerCurve);
        for (let i = 0; i < pts.length - 1; i++) {
          linePositions.push(pts[i].x, pts[i].y, pts[i].z, pts[i + 1].x, pts[i + 1].y, pts[i + 1].z);
          lineColors.push(col.r, col.g, col.b, col.r, col.g, col.b);
        }

        streamCurves.push({
          edge,
          curve,
          mid: curve.getPoint(0.5),
          color: colorHex,
          score: src.degree + tgt.degree,
        });
      }

      let baseLineMat: THREE.LineBasicMaterial | null = null;
      if (linePositions.length > 0) {
        const lineGeo = new THREE.BufferGeometry();
        lineGeo.setAttribute('position', new THREE.Float32BufferAttribute(linePositions, 3));
        lineGeo.setAttribute('color', new THREE.Float32BufferAttribute(lineColors, 3));
        baseLineMat = new THREE.LineBasicMaterial({
          vertexColors: true,
          transparent: true,
          opacity: 0.34,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        scene.add(new THREE.LineSegments(lineGeo, baseLineMat));
      }

      const topIdleIds = new Set(
        streamCurves
          .slice()
          .sort((a, b) => b.score - a.score)
          .slice(0, 16)
          .map((s) => s.edge.id),
      );

      const streams: AxonStream[] = streamCurves.slice(0, 120).map((entry, idx) => {
        const tubeGeo = new THREE.TubeGeometry(entry.curve, 22, 0.042, 6, false);
        const tubeMat = new THREE.MeshBasicMaterial({
          color: entry.color,
          transparent: true,
          opacity: 0.52,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const tube = new THREE.Mesh(tubeGeo, tubeMat);
        tube.visible = false;

        const impulseHeadMat = new THREE.SpriteMaterial({
          map: glowTexture,
          color: '#ffffff',
          transparent: true,
          opacity: 0.95,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const impulseHead = new THREE.Sprite(impulseHeadMat);
        impulseHead.scale.set(1.1, 1.1, 1);
        impulseHead.visible = false;

        const impulseTailMat = new THREE.SpriteMaterial({
          map: glowTexture,
          color: entry.color,
          transparent: true,
          opacity: 0.72,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        });
        const impulseTail = new THREE.Sprite(impulseTailMat);
        impulseTail.scale.set(1.6, 1.6, 1);
        impulseTail.visible = false;

        scene.add(tube, impulseTail, impulseHead);
        return {
          edge: entry.edge,
          curve: entry.curve,
          mid: entry.mid,
          color: entry.color,
          tube,
          tubeMat,
          impulseHead,
          impulseHeadMat,
          impulseTail,
          impulseTailMat,
          phase: (idx * 0.21) % 1,
          speed: 0.26 + (idx % 5) * 0.045,
        };
      });

      const topHubIds = [...topHubSet];

      let rafId = 0;
      let pointerDragging = false;
      let lastTime = performance.now();
      let animClock = 0;
      let lastPinSig = '';

      const state = {
        camera,
        controls,
        nodeMap,
        boundsRadius: computed.boundsRadius,
        requestRender: () => {},
        tweenTarget: null as THREE.Vector3 | null,
        tweenCameraPos: null as THREE.Vector3 | null,
        selectedId,
        hoveredId: null as string | null,
        autoOrbit,
        edgeLabels,
      };
      sceneRef.current = state;

      const hostHandle = container as HTMLDivElement & {
        __projectNode?: (nodeId: string) => { x: number; y: number; visible: boolean } | null;
      };
      hostHandle.__projectNode = (nodeId: string) => {
        const visual = nodeMap.get(nodeId);
        if (!visual) return null;
        camera.updateMatrixWorld();
        const p = visual.position.clone().project(camera);
        return {
          x: (p.x * 0.5 + 0.5) * container.clientWidth,
          y: (-p.y * 0.5 + 0.5) * container.clientHeight,
          visible: p.z >= -1 && p.z <= 1,
        };
      };

      const updatePins = () => {
        const w = container.clientWidth;
        const h = container.clientHeight;
        if (w < 40 || h < 40) return;

        const nextPins: ScreenPin[] = [];
        const focusId = state.selectedId || state.hoveredId;
        const placed = new Set<string>();

        const pushPin = (id: string, pos: THREE.Vector3, label: string, tone: ScreenPin['tone']) => {
          if (placed.has(id)) return;
          const p = pos.clone().project(camera);
          if (p.z < -1 || p.z > 1) return;
          const x = (p.x * 0.5 + 0.5) * w;
          let y = (-p.y * 0.5 + 0.5) * h;
          const maxPinX = w > 980 ? w - 342 : w - 20;
          // Respect top HUD (-24px pill margin) and bottom HUD
          if (x < 24 || x > maxPinX || y < 128 || y > h - 92) return;
          while (nextPins.some((other) => Math.abs(other.x - x) < 128 && Math.abs(other.y - y) < 24)) {
            y += 26;
          }
          if (y > h - 92) y = Math.max(128, y - 52);
          placed.add(id);
          nextPins.push({ id, label, tone, x, y });
        };

        camera.updateMatrixWorld();
        if (state.hoveredId && nodeMap.has(state.hoveredId)) {
          const v = nodeMap.get(state.hoveredId)!;
          pushPin(v.node.id, v.position, shortLabel(v.node), 'hover');
        }
        if (state.selectedId && nodeMap.has(state.selectedId)) {
          const v = nodeMap.get(state.selectedId)!;
          pushPin(v.node.id, v.position, shortLabel(v.node), 'selected');
          const neighbors = [...(neighborLookup.get(state.selectedId) ?? [])].slice(0, 4);
          for (const nid of neighbors) {
            const nv = nodeMap.get(nid);
            if (nv) pushPin(nid, nv.position, shortLabel(nv.node), 'neighbor');
          }
          if (state.edgeLabels) {
            let shownEdges = 0;
            for (const s of streams) {
              if (shownEdges >= 5) break;
              if (s.edge.source === state.selectedId || s.edge.target === state.selectedId) {
                const rawSubtype = s.edge.subtype || '';
                const label =
                  (rawSubtype && (relationNamesRef.current[rawSubtype] || rawSubtype)) ||
                  relationNamesRef.current[s.edge.type] ||
                  s.edge.type;
                pushPin(`edge:${s.edge.id}`, s.mid, label, 'edge');
                shownEdges++;
              }
            }
          }
        } else if (!focusId) {
          for (const hid of topHubIds) {
            const v = nodeMap.get(hid);
            if (v) pushPin(hid, v.position, shortLabel(v.node), 'hub');
          }
        }

        const sig = nextPins.map((p) => `${p.id}:${Math.round(p.x)}:${Math.round(p.y)}:${p.tone}`).join('|');
        if (sig !== lastPinSig) {
          lastPinSig = sig;
          setPins(nextPins);
        }
      };

      const renderFrame = (now: number) => {
        const dt = Math.min(0.064, Math.max(0, (now - lastTime) / 1000));
        lastTime = now;
        animClock += dt;

        const focusId = state.selectedId || state.hoveredId;
        const focusNeighbors = focusId ? neighborLookup.get(focusId) ?? new Set<string>() : null;

        if (baseLineMat) baseLineMat.opacity = focusId ? 0.12 : 0.36;
        if (dendriteMat) dendriteMat.opacity = focusId ? 0.22 : 0.48;

        // Animate biological neuron respiration, Fresnel rims, and concentric ripples
        for (const [id, v] of nodeMap.entries()) {
          const isSelected = id === state.selectedId;
          const isHovered = id === state.hoveredId;
          const isNeighbor = Boolean(focusNeighbors?.has(id));
          const dimmed = Boolean(focusId) && !isSelected && !isHovered && !isNeighbor;

          const breath = 1 + Math.sin(animClock * 1.85 + v.phase) * 0.045;
          const sFactor = (isSelected ? 1.28 : isHovered ? 1.2 : isNeighbor ? 1.1 : dimmed ? 0.86 : 1) * breath;
          const somaScale = v.baseScale * sFactor;

          v.soma.scale.set(somaScale, somaScale, somaScale);
          v.somaMat.uniforms.uColor.value.copy(dimmed ? v.dimColor : v.baseColor);
          v.somaMat.uniforms.uOpacity.value = dimmed ? 0.34 : isSelected ? 1 : 0.92;
          v.somaMat.uniforms.uIntensity.value = isSelected ? 1.35 : isHovered ? 1.15 : isNeighbor ? 0.95 : dimmed ? 0.12 : 0.72;

          v.nucleus.scale.set(somaScale * 1.12, somaScale * 0.92, somaScale);
          v.nucleusMat.color.copy(dimmed ? v.dimColor : v.baseColor);
          v.nucleusMat.emissive.copy(dimmed ? v.dimColor : v.baseColor);
          v.nucleusMat.emissiveIntensity = isSelected ? 1.45 : isHovered ? 1.25 : isNeighbor ? 1.05 : dimmed ? 0.2 : 0.92;
          v.nucleusMat.opacity = dimmed ? 0.28 : 0.96;

          v.glowMat.color.copy(dimmed ? v.dimColor : v.baseColor);
          v.glowMat.opacity = dimmed ? 0.08 : isSelected ? 0.62 : isHovered ? 0.52 : 0.34;
          const gSize = (dimmed ? 1.3 : isSelected ? 2.85 : 2.1) * somaScale;
          v.glow.scale.set(gSize, gSize, 1);

          const showRipple = isSelected || isHovered || (v.isHub && !focusId);
          v.ripple.visible = showRipple;
          if (showRipple) {
            const wave = (animClock * 0.65 + v.phase * 0.2) % 1;
            const rScale = somaScale * (isSelected ? 2.6 + wave * 1.9 : 2.4 + wave * 1.2);
            v.ripple.scale.set(rScale, rScale, 1);
            v.rippleMat.color.copy(isSelected ? new THREE.Color('#ffbe55') : v.baseColor);
            v.rippleMat.opacity = (isSelected ? 0.75 : isHovered ? 0.6 : 0.34) * (1 - wave * 0.65);
          }
        }

        // Action potential impulses racing along active axonal pathways
        let hasAnimatedStreams = false;
        for (const s of streams) {
          const incident = focusId ? s.edge.source === focusId || s.edge.target === focusId : topIdleIds.has(s.edge.id);
          if (!incident) {
            s.tube.visible = false;
            s.impulseHead.visible = false;
            s.impulseTail.visible = false;
            continue;
          }
          hasAnimatedStreams = true;
          s.tube.visible = true;
          s.tubeMat.opacity = focusId ? 0.72 : 0.38;

          const tHead = (animClock * s.speed + s.phase) % 1;
          const tTail = (tHead - 0.035 + 1) % 1;
          s.impulseHead.visible = true;
          s.impulseHead.position.copy(s.curve.getPoint(tHead));
          s.impulseHeadMat.opacity = focusId ? 0.96 : 0.78;
          s.impulseTail.visible = true;
          s.impulseTail.position.copy(s.curve.getPoint(tTail));
          s.impulseTailMat.opacity = focusId ? 0.75 : 0.52;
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

        controls.autoRotate = state.autoOrbit && !tweening;
        const moved = controls.update();
        composer.render();
        updatePins();

        if (pointerDragging || state.autoOrbit || hasAnimatedStreams || moved || tweening) {
          rafId = requestAnimationFrame(renderFrame);
        } else {
          rafId = 0;
        }
      };

      const requestRender = () => {
        if (!rafId) {
          lastTime = performance.now();
          rafId = requestAnimationFrame(renderFrame);
        }
      };
      state.requestRender = requestRender;

      const onUserStart = () => {
        pointerDragging = true;
        state.tweenTarget = null;
        state.tweenCameraPos = null;
        if (state.autoOrbit) {
          state.autoOrbit = false;
          controls.autoRotate = false;
          onUserInteractRef.current?.();
        }
        requestRender();
      };
      const onUserEnd = () => {
        pointerDragging = false;
        requestRender();
      };
      const onWheel = () => {
        requestRender();
      };
      const onControlsChange = () => requestRender();
      controls.addEventListener('start', onUserStart);
      controls.addEventListener('end', onUserEnd);
      controls.addEventListener('change', onControlsChange);

      const raycaster = new THREE.Raycaster();
      const pointer = new THREE.Vector2();
      let downX = 0;
      let downY = 0;

      const pickAt = (clientX: number, clientY: number): NeuronVisual | null => {
        const rect = renderer.domElement.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return null;
        pointer.set(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
        raycaster.setFromCamera(pointer, camera);
        const hits = raycaster.intersectObjects(pickables, false);
        for (const hit of hits) {
          const id = hit.object.userData?.nodeId;
          if (typeof id === 'string') return nodeMap.get(id) ?? null;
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
        const hit = pickAt(e.clientX, e.clientY);
        onSelectRef.current(hit ? hit.node.id : null);
      };
      const onDoubleClick = (e: MouseEvent) => {
        const hit = pickAt(e.clientX, e.clientY);
        if (!hit) return;
        onSelectRef.current(hit.node.id);
        const dir =
          hit.position.length() > 0.4 ? hit.position.clone().normalize() : new THREE.Vector3(0.2, 0.25, 1).normalize();
        const dist = Math.max(9.5, Math.min(18, computed.boundsRadius * 0.72));
        state.tweenTarget = hit.position.clone();
        state.tweenCameraPos = hit.position.clone().addScaledVector(dir, dist).add(new THREE.Vector3(0, 1.8, 0));
        requestRender();
      };
      const onPointerMove = (e: PointerEvent) => {
        if (pointerDragging || e.buttons !== 0) {
          renderer.domElement.style.cursor = 'grabbing';
          requestRender();
          return;
        }
        const hit = pickAt(e.clientX, e.clientY);
        const rect = container.getBoundingClientRect();
        renderer.domElement.style.cursor = hit ? 'pointer' : 'grab';
        const nextHovered = hit ? hit.node.id : null;
        if (nextHovered !== state.hoveredId) {
          state.hoveredId = nextHovered;
          requestRender();
        }
        if (hit) {
          setHovered({
            node: hit.node,
            degree: hit.degree,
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
      renderer.domElement.addEventListener('dblclick', onDoubleClick);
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

      renderFrame(performance.now());

      return () => {
        if (rafId) cancelAnimationFrame(rafId);
        resizeObserver.disconnect();
        controls.removeEventListener('start', onUserStart);
        controls.removeEventListener('end', onUserEnd);
        controls.removeEventListener('change', onControlsChange);
        renderer.domElement.removeEventListener('pointerdown', onPointerDown);
        renderer.domElement.removeEventListener('pointerup', onPointerUp);
        renderer.domElement.removeEventListener('dblclick', onDoubleClick);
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
        sceneRef.current = null;
      };
    }, [graphSignature]);

    useEffect(() => {
      const state = sceneRef.current;
      if (!state) return;
      state.selectedId = selectedId;
      state.autoOrbit = autoOrbit;
      state.edgeLabels = edgeLabels;
      state.requestRender();
    }, [selectedId, autoOrbit, edgeLabels]);

    return (
      <div
        ref={hostRef}
        className="memory-canvas memory-3d-canvas"
        role="region"
        aria-label={t('记忆神经元三维视图，可拖拽旋转、滚轮缩放、点击胞体查看原话')}
        data-node-count={nodes.length}
        data-edge-count={edges.length}
        data-layout={layout}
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
              {typeNames[hovered.node.type] || hovered.node.type} · {t('{0} 条突触连接', hovered.degree)}
            </strong>
            <span>{hovered.node.content || hovered.node.id}</span>
          </div>
        )}
      </div>
    );
  },
);
