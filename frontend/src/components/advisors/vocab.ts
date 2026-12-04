export const CATEGORIES = [
  'health',
  'connections',
  'vacuum',
  'indexes',
  'queries',
  'replication',
  'storage',
  'configuration',
  'timescale',
] as const;

export const LEVELS = ['alarm', 'suggestion', 'info'] as const;

export const LANGUAGES = ['sql', 'shell'] as const;

export const SUBJECT_TYPES = ['statement', 'relation', 'index', 'page'] as const;

export const SUBJECT_PAGES = [
  'overview',
  'backends',
  'locks',
  'queries',
  'tables',
  'indexes',
  'statistics',
  'vacuum',
  'io',
  'replication',
  'timescale',
  'configuration',
  'settings',
] as const;
