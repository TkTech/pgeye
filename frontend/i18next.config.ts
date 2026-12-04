import { defineConfig } from 'i18next-cli';

export default defineConfig({
  locales: ['en'],

  extract: {
    input: ['src/**/*.{ts,tsx}'],
    ignore: ['src/lib/generated/**'],
    output: 'src/locales/{{language}}/{{namespace}}.json',
    defaultNS: 'common',
    primaryLanguage: 'en',
    transComponents: ['Trans'],
    removeUnusedKeys: true,
    sort: true,
    indentation: 2,
    preservePatterns: [
      'advisor.category.*',
      'advisor.level.*',
      'advisor.language.*',
      'advisor.view.*',
      'org.permissions.labels.*',
      'targets.status.*',
      'activity.labels.idleTxAborted',
      'activity.labels.unknownState',
      'targets.agentDownload.x86_64',
      'targets.agentDownload.aarch64',
    ],
  },

  types: {
    input: ['src/locales/en/*.json'],
    basePath: 'src/locales/en',
    output: 'src/types/i18next.d.ts',
  },
});
