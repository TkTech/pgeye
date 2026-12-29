import { defineConfig } from 'orval';

export default defineConfig({
  pgeye: {
    input: {
      override: {
        transformer(spec) {
          // Orval reserves models/index.ts for its barrel file.
          const schemas = spec.components?.schemas;
          if (!schemas?.Index) return spec;
          schemas.CatalogIndex = schemas.Index;
          delete schemas.Index;
          function updateRefs(node: unknown) {
            if (!node || typeof node !== 'object') return;
            if ('$ref' in node && node.$ref === '#/components/schemas/Index') node.$ref = '#/components/schemas/CatalogIndex';
            for (const child of Object.values(node)) updateRefs(child);
          }
          updateRefs(spec);
          return spec;
        },
      },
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
