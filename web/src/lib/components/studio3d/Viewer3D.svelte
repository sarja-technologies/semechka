<script lang="ts">
  // The 3D viewer (three.js, bundled with the app: nothing is loaded from another site). Orbit, pan and zoom; Textured, Geometry (plain grey, no textures) and Wireframe;
  // reset view; and, when the file carries pictures (base colour, normal, roughness/metal, occlusion, emissive), a strip of them that opens larger.
  // It shows the file it is given and nothing else: a GLB, OBJ, PLY or STL from a URL, or a file the person has just opened on this computer.
  import { onMount, untrack } from 'svelte';
  import * as THREE from 'three';
  import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
  import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
  import { OBJLoader } from 'three/examples/jsm/loaders/OBJLoader.js';
  import { PLYLoader } from 'three/examples/jsm/loaders/PLYLoader.js';
  import { STLLoader } from 'three/examples/jsm/loaders/STLLoader.js';
  import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
  import Modal from '$lib/components/Modal.svelte';
  import Icon from '$lib/components/Icon.svelte';

  type Mode = 'textured' | 'geometry' | 'wireframe';
  let { url = '', file = null, name = '', label = '3D model' }: { url?: string; file?: File | null; name?: string; label?: string } = $props();

  let host: HTMLDivElement | undefined = $state();
  let phase = $state<'loading' | 'ready' | 'error'>('loading');
  let err = $state('');
  let mode = $state<Mode>('textured');
  let channels = $state<{ key: string; label: string; url: string }[]>([]);
  let big = $state<{ label: string; url: string } | null>(null);
  let bigOpen = $state(false);
  let tris = $state(0);
  let hasMaterials = $state(false);

  let renderer: THREE.WebGLRenderer | null = null, scene: THREE.Scene, camera: THREE.PerspectiveCamera, controls: OrbitControls, root: THREE.Object3D | null = null, envTex: THREE.Texture | null = null;
  const originals = new Map<THREE.Mesh, THREE.Material | THREE.Material[]>();
  let clay: THREE.MeshStandardMaterial, wire: THREE.MeshBasicMaterial;
  let box = new THREE.Box3(), loadId = 0, raf = 0, ro: ResizeObserver | null = null;

  const render = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(() => renderer?.render(scene, camera)); };
  const extOf = (s: string) => (s.split('?')[0].split('.').pop() || '').toLowerCase();

  function cssColor(v: string, fallback: string) { try { const c = getComputedStyle(host!).getPropertyValue(v).trim(); return new THREE.Color(c || fallback); } catch { return new THREE.Color(fallback); } }

  function setup() {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'high-performance' });
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    renderer.setClearColor(0x000000, 0);
    const cv = renderer.domElement;
    cv.tabIndex = 0;
    cv.setAttribute('aria-roledescription', '3D viewer');
    cv.setAttribute('aria-label', `${label}. Drag to orbit, right-drag or two fingers to pan, scroll or pinch to zoom. Arrow keys pan, 0 resets the view.`);
    cv.style.touchAction = 'none';
    host!.prepend(cv);
    scene = new THREE.Scene();
    const pm = new THREE.PMREMGenerator(renderer);
    envTex = pm.fromScene(new RoomEnvironment(), 0.04).texture;
    pm.dispose();
    scene.environment = envTex;
    const sun = new THREE.DirectionalLight(0xffffff, 1.4);
    sun.position.set(2, 3, 2);
    scene.add(sun, new THREE.HemisphereLight(0xffffff, 0x888888, 0.5));
    camera = new THREE.PerspectiveCamera(40, 1, 0.01, 1000);
    controls = new OrbitControls(camera, cv);
    controls.enableDamping = false;
    controls.screenSpacePanning = true;
    controls.listenToKeyEvents(cv);
    controls.addEventListener('change', render);
    clay = new THREE.MeshStandardMaterial({ color: 0xb9bcc0, roughness: 0.85, metalness: 0, side: THREE.DoubleSide, flatShading: false });
    wire = new THREE.MeshBasicMaterial({ color: 0x66707a, wireframe: true });
    cv.addEventListener('keydown', (e) => { if (e.key === '0') reset(); });
    cv.addEventListener('dblclick', () => reset());
    ro = new ResizeObserver(resize);
    ro.observe(host!);
    resize();
  }

  function resize() {
    if (!renderer || !host) return;
    const w = Math.max(1, host.clientWidth), h = Math.max(1, host.clientHeight);
    renderer.setSize(w, h, false);
    renderer.domElement.style.width = '100%'; renderer.domElement.style.height = '100%';
    camera.aspect = w / h; camera.updateProjectionMatrix();
    render();
  }

  function reset() {
    if (!root) return;
    box = new THREE.Box3().setFromObject(root);
    const size = box.getSize(new THREE.Vector3()), c = box.getCenter(new THREE.Vector3());
    const r = Math.max(size.x, size.y, size.z) || 1;
    camera.near = r / 500; camera.far = r * 200; camera.updateProjectionMatrix();
    const d = (r * 0.62) / Math.tan((camera.fov * Math.PI) / 360);
    camera.position.copy(c).add(new THREE.Vector3(0.75, 0.5, 1).normalize().multiplyScalar(d * 1.25));
    controls.target.copy(c); controls.minDistance = r * 0.05; controls.maxDistance = r * 40; controls.update();
    render();
  }

  function clear() {
    if (root) {
      scene.remove(root);
      root.traverse((o) => {
        const m = o as THREE.Mesh;
        if (!m.isMesh) return;
        m.geometry.dispose();
        for (const mat of ([] as THREE.Material[]).concat(originals.get(m) ?? m.material)) {
          for (const v of Object.values(mat)) if (v && (v as THREE.Texture).isTexture) (v as THREE.Texture).dispose();
          mat.dispose();
        }
      });
    }
    root = null; originals.clear(); channels = []; tris = 0;
  }

  const CH: [string, string][] = [['map', 'Base colour'], ['normalMap', 'Normal'], ['metalnessMap', 'Roughness and metal'], ['aoMap', 'Occlusion'], ['emissiveMap', 'Emissive']];
  function textureUrl(t: THREE.Texture, max: number): string {
    const img = t.image as CanvasImageSource & { width: number; height: number };
    const k = Math.min(1, max / Math.max(img.width, img.height, 1)), c = document.createElement('canvas');
    c.width = Math.max(1, Math.round(img.width * k)); c.height = Math.max(1, Math.round(img.height * k));
    c.getContext('2d')!.drawImage(img, 0, 0, c.width, c.height);
    return c.toDataURL('image/jpeg', 0.88);
  }
  function collect() {
    const seen = new Set<THREE.Texture>(), out: { key: string; label: string; url: string }[] = [];
    let mats = false;
    root!.traverse((o) => {
      const m = o as THREE.Mesh;
      if (!m.isMesh) return;
      tris += (m.geometry.index ? m.geometry.index.count : m.geometry.attributes.position.count) / 3;
      for (const mat of ([] as THREE.Material[]).concat(m.material)) {
        mats = true;
        for (const [k, l] of CH) {
          const t = (mat as any)[k] as THREE.Texture | null;
          if (t && t.image && !seen.has(t)) { seen.add(t); try { out.push({ key: k, label: l, url: textureUrl(t, 512) }); } catch { /* a texture that cannot be drawn is just not previewed */ } }
        }
      }
    });
    hasMaterials = mats; channels = out;
  }

  async function bytes(): Promise<ArrayBuffer> {
    if (file) return file.arrayBuffer();
    const r = await fetch(url, { credentials: 'same-origin' });
    if (!r.ok) throw new Error(r.status === 404 ? 'The file is no longer available.' : r.status === 503 || r.status === 502 ? 'The 3D service cannot be reached right now, so the file cannot be shown. Try again in a moment.' : `The file could not be loaded (${r.status}).`);
    return r.arrayBuffer();
  }

  async function parse(buf: ArrayBuffer, ext: string): Promise<THREE.Object3D> {
    if (ext === 'glb' || ext === 'gltf') {
      const l = new GLTFLoader();
      // pictures inside a GLB are decoded from in-page blobs; the page's content policy allows blob images, not fetching them, so use the plain image loader
      l.register((p: any) => { p.textureLoader = new THREE.TextureLoader(p.options.manager); return { name: 'semechka_texture_loader' }; });
      const g: any = await new Promise((res, rej) => l.parse(buf, '', res, rej));
      return g.scene;
    }
    if (ext === 'obj') return new OBJLoader().parse(new TextDecoder().decode(buf));
    const geo = ext === 'ply' ? new PLYLoader().parse(buf) : new STLLoader().parse(buf);
    if (!geo.attributes.normal) geo.computeVertexNormals();
    return new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ color: 0xcfd2d6, roughness: 0.8, vertexColors: !!geo.attributes.color, side: THREE.DoubleSide }));
  }

  async function load(u: string, f: File | null) {
    const id = ++loadId;
    phase = 'loading'; err = '';
    try {
      const ext = extOf(f?.name || name || u);
      if (!['glb', 'gltf', 'obj', 'ply', 'stl'].includes(ext)) throw new Error('This kind of file cannot be shown here. Download it to open it in another program.');
      const obj = await parse(await bytes(), ext);
      if (id !== loadId) { obj.traverse((o) => (o as THREE.Mesh).geometry?.dispose?.()); return; }
      clear();
      let meshes = 0;
      obj.traverse((o) => { if ((o as THREE.Mesh).isMesh) { meshes++; originals.set(o as THREE.Mesh, (o as THREE.Mesh).material); } });
      if (!meshes) throw new Error('The file has no surface to show.');
      root = obj; scene.add(obj);
      collect();
      mode = 'textured'; applyMode(); reset();
      phase = 'ready';
    } catch (e) {
      if (id !== loadId) return;
      clear(); render();
      err = e instanceof Error && e.message ? e.message : 'The 3D file could not be shown.';
      phase = 'error';
    }
  }

  function applyMode() {
    if (!root) return;
    wire.color = cssColor('--fg-muted', '#66707a');
    for (const [m, orig] of originals) m.material = mode === 'textured' ? orig : mode === 'geometry' ? clay : wire;
    render();
  }

  onMount(() => {
    setup();
    return () => { loadId++; cancelAnimationFrame(raf); ro?.disconnect(); clear(); controls?.dispose(); envTex?.dispose(); clay?.dispose(); wire?.dispose(); renderer?.dispose(); renderer?.forceContextLoss(); renderer?.domElement.remove(); renderer = null; };
  });
  $effect(() => { const u = url, f = file; void name; if (renderer) untrack(() => load(u, f)); });
  $effect(() => { void mode; untrack(applyMode); });

  function open(c: { label: string; url: string }) { big = c; bigOpen = true; }
</script>

<div class="v3" data-state={phase} data-mode={mode} data-tris={Math.round(tris)} data-channels={channels.length} data-testid="viewer3d">
  <div class="stage" bind:this={host}>
    {#if phase === 'loading'}<p class="ov muted small" role="status">Loading the 3D file…</p>{/if}
    {#if phase === 'error'}<div class="ov"><div class="notice bad" role="alert"><div>{err}</div></div></div>{/if}
  </div>
  <div class="bar">
    <div class="seg" role="radiogroup" aria-label="How to draw the model">
      <button type="button" role="radio" aria-checked={mode === 'textured'} class:on={mode === 'textured'} onclick={() => (mode = 'textured')} disabled={phase !== 'ready'} data-testid="mode-textured">Textured</button>
      <button type="button" role="radio" aria-checked={mode === 'geometry'} class:on={mode === 'geometry'} onclick={() => (mode = 'geometry')} disabled={phase !== 'ready'} data-testid="mode-geometry">Geometry</button>
      <button type="button" role="radio" aria-checked={mode === 'wireframe'} class:on={mode === 'wireframe'} onclick={() => (mode = 'wireframe')} disabled={phase !== 'ready'} data-testid="mode-wireframe">Wireframe</button>
    </div>
    <button type="button" class="btn sm" onclick={reset} disabled={phase !== 'ready'} data-testid="reset-view"><Icon name="refresh" size={14} />Reset view</button>
  </div>
  {#if channels.length}
    <div class="chs" aria-label="Pictures in this file">
      {#each channels as c (c.key)}
        <button type="button" class="ch" onclick={() => open(c)} aria-label={`Show ${c.label} larger`} data-testid="channel"><img src={c.url} alt="" /><span>{c.label}</span></button>
      {/each}
    </div>
  {:else if phase === 'ready' && hasMaterials}
    <p class="small muted">This file has plain colours only: no pictures wrapped around it.</p>
  {/if}
</div>
<Modal bind:open={bigOpen} title={big?.label ?? ''} wide>{#if big}<img class="big" src={big.url} alt={big.label} />{/if}</Modal>

<style>
  .v3 { display: grid; gap: 8px; min-width: 0; }
  .stage { position: relative; width: 100%; aspect-ratio: 4 / 3; max-height: 68vh; min-height: 260px; border-radius: var(--radius); border: 1px solid var(--border); background: var(--bg-2); overflow: hidden; }
  .stage :global(canvas) { display: block; cursor: grab; outline: none; } .stage :global(canvas:active) { cursor: grabbing; }
  .stage:has(:global(canvas:focus-visible)) { outline: 2px solid var(--accent); outline-offset: 2px; }
  .ov { position: absolute; inset: 0; display: grid; place-items: center; padding: 16px; margin: 0; pointer-events: none; } .ov :global(.notice) { pointer-events: auto; margin: 0; }
  .bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  .seg { display: inline-flex; border: 1px solid var(--border-strong); border-radius: var(--radius-sm); padding: 2px; gap: 2px; }
  .seg button { all: unset; padding: 0 12px; height: 28px; display: inline-flex; align-items: center; border-radius: calc(var(--radius-sm) - 2px); cursor: pointer; font-size: 13px; }
  .seg button.on { background: var(--selected); font-weight: 600; } .seg button:focus-visible { outline: 2px solid var(--accent); } .seg button:disabled { opacity: 0.5; cursor: not-allowed; }
  .chs { display: flex; flex-wrap: wrap; gap: 8px; }
  .ch { all: unset; cursor: pointer; display: grid; gap: 4px; width: 88px; font-size: 12px; color: var(--fg-muted); }
  .ch img { width: 88px; height: 88px; object-fit: cover; border-radius: var(--radius-sm); border: 1px solid var(--border); background: var(--bg-2); }
  .ch:hover { color: var(--fg); } .ch:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: var(--radius-sm); }
  .big { max-width: 100%; max-height: 70vh; display: block; margin: 0 auto; border-radius: var(--radius-sm); }
  @media (max-width: 899px) { .stage { aspect-ratio: 1 / 1; max-height: 60vh; } }
</style>
