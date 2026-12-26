// A deliberately narrow lint: unused imports and unused variables only.
//
// This is not a style check. It exists so that the categories the codebase
// cleanup removed by hand (docs/design/codebase-cleanup-plan.md, P5.10) do not
// grow back. Run it with `yarn lint`.
import tseslint from 'typescript-eslint'
import vueParser from 'vue-eslint-parser'

const unused = {
  '@typescript-eslint/no-unused-vars': ['error', {
    // Parameters are often dictated by a caller (event handlers, callbacks).
    args: 'none',
    caughtErrors: 'none',
    ignoreRestSiblings: true,
    // A leading underscore marks a name as intentionally unused.
    varsIgnorePattern: '^_',
  }],
}

export default [
  {
    ignores: [
      '.nuxt/**', '.output/**', 'node_modules/**', 'dist/**', 'public/**',
      'patches/**', 'tests/**', 'playwright-report/**', 'test-results/**',
    ],
  },
  {
    files: ['**/*.vue'],
    languageOptions: {
      parser: vueParser,
      parserOptions: { parser: tseslint.parser, ecmaVersion: 'latest', sourceType: 'module', extraFileExtensions: ['.vue'] },
    },
    plugins: { '@typescript-eslint': tseslint.plugin },
    rules: unused,
  },
  {
    files: ['**/*.ts', '**/*.mts'],
    languageOptions: { parser: tseslint.parser, parserOptions: { ecmaVersion: 'latest', sourceType: 'module' } },
    plugins: { '@typescript-eslint': tseslint.plugin },
    rules: unused,
  },
]
