<script lang="ts">
  // The model chip in the Work composer: the one model the person chooses (the orchestrator). It names the model the lead
  // really uses (the running lead's, else the conversation's, project's or profile's choice). There is no permission chip:
  // every run gets the administrator's setting.
  import ChipMenu from './ChipMenu.svelte';
  import ModelPicker from './ModelPicker.svelte';
  import { modelLabel, roleModel } from '$lib/work2/store.svelte';
  import type { Mode, ModelPrefs, Profile, Project } from '$lib/work2/types';

  let { profile, project = null, overrides = null, liveModel = '', onmodels }:
    { profile: Profile | null; project?: Project | null; mode?: Mode | null; overrides?: ModelPrefs | null; liveModel?: string; workspace?: string;
      onmode?: (m: Mode | null) => Promise<boolean | void>; onmodels: (next: ModelPrefs) => Promise<boolean | void> } = $props();

  const lead = $derived(roleModel('orchestrator', overrides, project?.model_prefs, profile?.model_prefs));
  const leadLabel = $derived(liveModel || (lead.id ? modelLabel(lead.id) : 'Automatic model'));
</script>

<ChipMenu label={leadLabel} icon="cpu" name="Model" title={`Model: ${leadLabel}`} testid="model-chip" wide>
  {#snippet children()}
    <ModelPicker overrides={overrides ?? {}} project={project?.model_prefs ?? null} profile={profile?.model_prefs ?? null} onchange={onmodels} />
  {/snippet}
</ChipMenu>
