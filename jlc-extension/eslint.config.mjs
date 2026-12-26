export default [
  { ignores: ['node_modules/**', 'coverage/**'] },
  {
    files: ['**/*.js', '**/*.mjs'],
    rules: {
      'no-dupe-args': 'error',
      'no-dupe-class-members': 'error',
      'no-dupe-keys': 'error',
      'no-duplicate-case': 'error',
      'no-func-assign': 'error',
      'no-invalid-regexp': 'error',
      'no-setter-return': 'error',
      'no-unsafe-finally': 'error',
      'no-unreachable': 'error',
      'valid-typeof': 'error',
    },
  },
  { files: ['**/*.js'], languageOptions: { sourceType: 'script' } },
];
