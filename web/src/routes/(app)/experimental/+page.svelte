<script lang="ts">
  // Experiments: advanced and still-changing tools, in one list. Pictures, videos and Work Mode are not here: they belong to the conversation in Chat. Each tool opens on its own screen; a tool the server does not offer to this person is not listed.
  import { app } from '$lib/session.svelte';
  import Icon from '$lib/components/Icon.svelte';
  const o = $derived(app.me?.ui?.operations ?? {});
  const x = $derived<Record<string, number>>(o.extras?.enabled ? o.extras.groups ?? {} : {});
  type Tool = { href: string; icon: string; title: string; what: string; on: boolean };
  const groups = $derived<{ title: string; tools: Tool[] }[]>([
    { title: 'Studios & editors', tools: [
      { href: '/openjutsu', icon: 'openjutsu', title: 'OpenJutsu Studio', what: 'Generate pictures and videos from words with shared generation history, or replace subjects in an uploaded video.', on: !!(o.image?.enabled || o.video?.enabled || o.openjutsu?.enabled) },
      { href: '/editor', icon: 'film', title: 'Video Studio', what: 'AI-native video creation workspace: generate images and queue multiple videos directly inside your project, arrange on a multitrack timeline with text, transitions, and audio, and export MP4.', on: !!o.editor?.enabled },
      { href: '/studio3d', icon: 'cube', title: '3D Studio', what: 'Make a 3D model from a picture, from several views or from photos of a real object, have a vision model read your reference photos, and look at, check and download the results.', on: !!o.studio3d?.enabled }
    ] },
    { title: 'Pictures', tools: [
      { href: '/imajutsu', icon: 'image', title: 'Picture studio', what: 'Edit a picture with words, replace a subject, paint over or extend an area, work from reference pictures, restyle, adjust. Shows exactly what is sent to the model (Imajutsu).', on: !!o.imajutsu?.enabled },
      { href: '/imajutsu?mode=upscale', icon: 'zoomin', title: 'Upscale', what: 'Make a picture larger: plain scaling (no new detail), or AI detail restoration with SeedVR2 or Real-ESRGAN where the server offers them.', on: !!o.imajutsu?.enabled },
      { href: '/imajutsu?mode=iphone_photo', icon: 'phone', title: 'iPhone Photo', what: 'A natural-looking phone photo; the app writes the prompt for the model and keeps the 9:16 shape.', on: !!o.imajutsu?.enabled },
      { href: '/experimental/image', icon: 'sliders', title: 'Advanced image', what: 'The Images screen with the model’s own controls: size, seed, negative prompt and steps.', on: !!o.image?.enabled }
    ] },
    { title: 'Full-screen pages', tools: [
      { href: '/image', icon: 'image', title: 'Images', what: 'A page of its own for pictures: prompt, model, optional reference and your recent results. The same pictures can be made in Chat.', on: !!o.image?.enabled },
      { href: '/video', icon: 'video', title: 'Videos', what: 'A page of its own for videos: prompt, model, optional starting picture, length and your recent results. The same videos can be made in Chat.', on: !!o.video?.enabled }
    ] },
    { title: 'Videos', tools: [
      { href: '/experimental/video', icon: 'sliders', title: 'Advanced video', what: 'The Videos screen with the model’s own controls: resolution, frame rate, seed, negative prompt and steps.', on: !!o.video?.enabled },
      { href: '/experimental/rea', icon: 'search', title: 'REA, video reverse engineer', what: 'Upload a video: the engine measures shots, camera, light, colour and transitions, and a vision model describes every shot and writes a prompt for a similar clip.', on: !!o.video?.enabled },
      { href: '/experimental/video-tools', icon: 'zoomin', title: 'Video tools', what: 'Make a video sharper and larger, or smoother with in-between frames, where the server offers it.', on: !!o.video?.enabled }
    ] },
    // tools an administrator enabled for this person (speech, music, picture tools, 3D); a group with none is not listed
    { title: 'Audio', tools: [
      { href: '/experimental/audio', icon: 'audio', title: 'Speech and music', what: 'Read text aloud with a preset voice, or make music from a description of its style.', on: !!x.audio }
    ] },
    { title: 'Tools', tools: [
      { href: '/experimental/tools', icon: 'image', title: 'Picture tools', what: 'Cut out the subject of a picture, split it into layers, or make a new picture in the look of a reference.', on: !!x.tools }
    ] },
    { title: '3D', tools: [
      { href: '/experimental/3d', icon: 'cube', title: 'Picture to 3D relief', what: 'Turn one picture into a 3D relief you can turn around and download (GLB). Only the surfaces the camera saw.', on: !!x['3d'] }
    ] }
  ].map((g) => ({ ...g, tools: g.tools.filter((t) => t.on) })).filter((g) => g.tools.length));
</script>
<svelte:head><title>Experiments</title></svelte:head>
<div class="wrap">
  <h1>Experiments</h1>
  <p class="muted lead">Advanced tools that give you more control and may be slower, rougher or change without notice. Pictures, videos and Work Mode are in Chat. What you make here is saved to the Library like everything else.</p>
  {#each groups as g (g.title)}
    <section aria-labelledby={`g-${g.title}`}>
      <h2 id={`g-${g.title}`}>{g.title}</h2>
      <ul>
        {#each g.tools as t (t.href)}
          <li><a href={t.href} class="tool"><span class="ic"><Icon name={t.icon} size={18} /></span><span class="tx"><strong>{t.title}</strong><span class="small muted">{t.what}</span></span><span class="go"><Icon name="chevron" size={16} /></span></a></li>
        {/each}
      </ul>
    </section>
  {:else}
    <div class="notice info" role="status"><div>No experimental tool is available to you. Pictures, videos and Work Mode are in Chat.</div></div>
  {/each}
</div>
<style>
  .wrap { max-width: 860px; width: 100%; margin: 0 auto; padding: 24px 24px 48px; display: grid; gap: 8px; align-content: start; }
  .lead { max-width: 62ch; margin-bottom: 12px; }
  section { margin-top: 12px; } h2 { font-size: 14px; color: var(--fg-muted); font-weight: 500; margin-bottom: 6px; }
  ul { list-style: none; margin: 0; padding: 0; border: 1px solid var(--border); border-radius: var(--radius-menu); background: var(--card-bg); overflow: hidden; }
  li + li { border-top: 1px solid var(--border); }
  .tool { display: grid; grid-template-columns: 36px minmax(0, 1fr) 20px; gap: 12px; align-items: center; padding: 14px 16px; color: var(--fg); text-decoration: none; }
  .tool:hover { background: var(--hover); text-decoration: none; } .tool:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .ic { width: 36px; height: 36px; display: grid; place-items: center; border-radius: var(--radius-sm); background: var(--bg-2); color: var(--fg-2); }
  .tx { display: grid; gap: 2px; min-width: 0; } .tx strong { font-weight: 600; font-size: 15px; } .go { color: var(--fg-muted); display: grid; }
  @media (max-width: 899px) { .wrap { padding: 16px 16px 32px; } }
</style>
