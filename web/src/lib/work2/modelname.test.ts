// Unit tests of the one model name used across Work (node --test, no browser).
import test from 'node:test';
import assert from 'node:assert/strict';
import { nameMany, nameOne, namesModel } from './modelname.ts';

test('a catalogue name that contains the model identifier is the name', () => {
  assert.equal(nameOne('Qwen3.8 Flash', 'qwen3.8-flash'), 'Qwen3.8 Flash');
  assert.equal(namesModel('Qwen3.8 Flash', 'qwen3.8-flash'), true);
});

test('a general name is shown with the identifier, so the person sees what the model is', () => {
  assert.equal(nameOne('Balanced', 'huihui-qwen3.8-flash-next-abliterated@UD-IQ4_XS'), 'Balanced · huihui-qwen3.8-flash-next-abliterated@UD-IQ4_XS');
  assert.equal(nameOne('Quick', 'qwen3.6-35b-a3b'), 'Quick · qwen3.6-35b-a3b');
});

test('a model without its own name shows its identifier in full, never a shortened one', () => {
  assert.equal(nameOne('', 'huihui-qwen3.8-flash-next-abliterated@UD-IQ4_XS'), 'huihui-qwen3.8-flash-next-abliterated@UD-IQ4_XS');
  assert.equal(nameOne('qwen3.6-35b-a3b', 'qwen3.6-35b-a3b'), 'qwen3.6-35b-a3b');
});

test('where two names are the same, the identifiers tell them apart, including the quantisation', () => {
  const names = nameMany([
    { alias: 'Balanced', id: 'huihui-qwen3.8-flash@UD-IQ4_XS' },
    { alias: 'Balanced', id: 'huihui-qwen3.8-flash@Q8_0' },
    { alias: 'Qwen3.6 35B', id: 'qwen3.6-35b-a3b' }
  ]);
  assert.notEqual(names[0], names[1]);
  assert.match(names[0], /IQ4_XS$/);
  assert.match(names[1], /Q8_0$/);
  assert.equal(names[2], 'Qwen3.6 35B · qwen3.6-35b-a3b', 'a name without the identifier shows both');
});
