// One name for a model, wherever Work shows it. The catalogue's own name is used when it names the model (it contains the
// model's identifier, as "Qwen3.8 Flash" does for qwen3.8-flash). A general name ("Balanced") is shown with the identifier, so the
// person can see which model it is. A model without its own name shows its identifier. Nothing is made up or shortened.
// Pure: the store and the components call it with the catalogue's data, and the unit tests check it.

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, '');

/** The catalogue name contains the identifier's name part (the part before the quantisation after "@"). */
export function namesModel(alias: string, id: string): boolean {
  const core = norm(id.split('@')[0]);
  return core.length >= 6 && norm(alias).includes(core);
}

/** One model's name on its own. */
export function nameOne(alias: string, id: string): string {
  const a = alias.trim(), i = id.trim();
  if (!i) return a;
  if (!a || a === i) return i;   // no name of its own: the identifier
  return namesModel(a, i) ? a : `${a} · ${i}`;
}

/** The names of a whole list, in order. Where two models would show the same text, each shows its identifier too, so they can
 * be told apart (the identifier carries the version and quantisation, such as IQ4_XS). */
export function nameMany(items: { alias: string; id: string }[]): string[] {
  const texts = items.map((x) => nameOne(x.alias, x.id));
  const count = new Map<string, number>();
  for (const t of texts) count.set(t, (count.get(t) ?? 0) + 1);
  return items.map((x, k) => {
    const t = texts[k];
    if ((count.get(t) ?? 0) < 2 || t.includes(x.id.trim())) return t;
    return `${t} · ${x.id.trim()}`;
  });
}
