<script lang="ts">
  // The two chips in the Work composer. The model chip names the model the lead really uses (the running lead's, else the
  // conversation's, project's or profile's choice) and opens the per-role picker; the mode chip names the mode runs here
  // really get (after the administrator, profile and project limits) and opens the mode menu.
  import ChipMenu from './ChipMenu.svelte';
  import ModelPicker from './ModelPicker.svelte';
  import ModeMenu from './ModeMenu.svelte';
  import { effectiveMode, modelLabel, MODE_LABEL, roleModel } from '$lib/work2/store.svelte';
  import type { Mode, ModelPrefs, Profile, Project } from '$lib/work2/types';

  let { profile, project = null, mode = null, overrides = null, liveModel = '', workspace, onmode, onmodels }:
    { profile: Profile | null; project?: Project | null; mode?: Mode | null; overrides?: ModelPrefs | null; liveModel?: string; workspace: string;
      onmode: (m: Mode | null) => Promise<boolean | void>; onmodels: (next: ModelPrefs) => Promise<boolean | void> } = $props();

  const eff = $derived(effectiveMode({ profile: profile?.permission_mode ?? null, project: project?.permission_mode ?? null, conversation: mode }));
  const inherited = $derived<Mode>(project?.permission_mode ?? profile?.permission_mode ?? 'ask');
  const lead = $derived(roleModel('orchestrator', overrides, project?.model_prefs, profile?.model_prefs));
  const leadLabel = $derived(liveModel || (lead.id ? modelLabel(lead.id) : 'Server default model'));
  const modeTitle = $derived(eff.cappedBy ? `${MODE_LABEL[eff.mode]}: limited by the ${eff.cappedBy}` : `Permission mode: ${MODE_LABEL[eff.mode]}`);
</script>

<ChipMenu label={leadLabel} icon="cpu" name="Models" title={`Lead model: ${leadLabel}`} testid="model-chip" wide>
  {#snippet children()}
    <ModelPicker overrides={overrides ?? {}} project={project?.model_prefs ?? null} profile={profile?.model_prefs ?? null} onchange={onmodels} />
  {/snippet}
</ChipMenu>
<ChipMenu label={MODE_LABEL[eff.mode]} icon={eff.mode === 'full' ? 'warn' : eff.mode === 'auto' ? 'play' : 'shield'} name="Permission mode" title={modeTitle} testid="mode-chip">
  {#snippet children(close)}
    <ModeMenu {eff} chosen={mode} inherit={inherited} {workspace} onchoose={onmode} {close} />
  {/snippet}
</ChipMenu>
