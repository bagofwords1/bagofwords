// DocViewer renders a document's blocks through child components (charts,
// images, diagrams). Nuxt registers components under a path-derived name
// (components/dashboard/DocFileEmbed.vue -> DashboardDocFileEmbed), so a bare
// <DocFileEmbed> tag only resolves when the file imports it. A tag that does
// not resolve renders nothing: the document silently loses that block.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const root = new URL('../../', import.meta.url);
const read = (f) => fs.readFileSync(new URL(f, root), 'utf8');

test('every component DocViewer renders is imported or registered under that name', () => {
  const source = read('components/dashboard/DocViewer.vue');
  const template = source.slice(source.indexOf('<template>'), source.lastIndexOf('</template>'));
  const script = source.slice(source.indexOf('<script'));
  const tags = [...new Set([...template.matchAll(/<([A-Z][A-Za-z0-9]*)[\s/>]/g)].map((m) => m[1]))];
  assert.ok(tags.length >= 3, `expected DocViewer to render child components, found ${tags}`);
  for (const tag of tags) {
    const imported = new RegExp(`import\\s+${tag}\\s+from\\s+['"]`).test(script);
    // Auto-registration only applies to a component at the components/ root.
    const autoRegistered = fs.existsSync(new URL(`components/${tag}.vue`, root));
    assert.ok(imported || autoRegistered, `<${tag}> is neither imported by DocViewer nor a root-level component`);
  }
});
