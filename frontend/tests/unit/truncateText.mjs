// utils/truncateText replaces six local copies (the *ResourceDisplay
// components and BuildExplorerModal). This pins what those copies did, so the
// shared function cannot drift from them.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const source = readFileSync(new URL('../../utils/truncateText.ts', import.meta.url), 'utf8');
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
const { truncateText } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);

// The body every replaced copy had.
const legacy = (text, maxLength) => {
  if (!text) return '';
  if (text.length <= maxLength) return text;
  return text.substring(0, maxLength) + '...';
};

const texts = ['', null, undefined, 'a', 'short', 'exactly ten', 'a much longer description of a table', 'שלום עולם, זהו טקסט ארוך', 'line one\nline two', '   '];
const limits = [0, 1, 5, 11, 20, 100];
for (const text of texts) {
  for (const limit of limits) {
    assert.equal(truncateText(text, limit), legacy(text, limit), `${JSON.stringify(text)} @ ${limit}`);
  }
}

// What the function promises on its own.
assert.equal(truncateText('abcdef', 3), 'abc...');
assert.equal(truncateText('abcdef', 6), 'abcdef', 'text that fits is unchanged');
assert.equal(truncateText('abcdef', 3, '…'), 'abc…', 'the marker can be a single ellipsis');
assert.equal(truncateText(null, 3), '');
console.log('truncateText: matches the replaced copies on', texts.length * limits.length, 'inputs');
