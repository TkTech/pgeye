import { defineConfig } from 'orval';

export default defineConfig({
  pgeye: {
    input: {
      target:
        process.env.PGEYE_OPENAPI_URL ?? 'http://127.0.0.1:8000/api/openapi.json',
    },
    output: {
      mode: 'tags-split',
      target: './src/lib/generated/endpoints.ts',
      schemas: './src/lib/generated/models',
      client: 'react-query',
      httpClient: 'fetch',
      urlEncodeParameters: true,
      clean: true,
      override: {
        mutator: {
          path: './src/lib/fetcher.ts',
          name: 'pgeyeFetch',
        },
        query: { signal: true },
        fetch: { includeHttpResponseReturnType: false },
      },
    },
  },
});
