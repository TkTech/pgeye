import { useTranslation } from 'react-i18next';


import type { JsonSchema, JsonSchemaProperty } from '@/lib/notificationSchema';

type Props = {
  schema: JsonSchema;
  value: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
  disabled?: boolean;
  idPrefix?: string;
};

function resolve(prop: JsonSchemaProperty, schema: JsonSchema): JsonSchemaProperty {
  const ref = prop.$ref ?? prop.allOf?.[0]?.$ref;
  if (!ref) return prop;
  const name = ref.split('/').pop();
  const target = name ? schema.$defs?.[name] : undefined;
  if (!target) return prop;
  const resolved = { ...target, ...prop };
  delete resolved.$ref;
  delete resolved.allOf;
  return resolved;
}

export function SchemaForm({ schema, value, onChange, disabled, idPrefix = 'sf' }: Props) {
  const { t } = useTranslation();
  const properties = schema.properties ?? {};
  const required = new Set(schema.required ?? []);

  const set = (name: string, next: unknown) => onChange({ ...value, [name]: next });

  return (
    <>
      {Object.entries(properties).map(([name, rawProp]) => {
        const prop = resolve(rawProp, schema);
        const id = `${idPrefix}-${name}`;
        const current = value[name] ?? prop.default ?? '';
        const label = prop.title ?? name;

        if (prop.type === 'boolean') {
          return (
            <div className="form-check mb-3" key={name}>
              <input
                className="form-check-input"
                type="checkbox"
                id={id}
                checked={Boolean(value[name] ?? prop.default ?? false)}
                disabled={disabled}
                onChange={(e) => set(name, e.target.checked)}
              />
              <label className="form-check-label" htmlFor={id}>
                {label}
              </label>
              {prop.description ? (
                <div className="form-text">{prop.description}</div>
              ) : null}
            </div>
          );
        }

        return (
          <div className="mb-3" key={name}>
            <label className="form-label" htmlFor={id}>
              {label}
              {required.has(name) ? <span className="text-danger ms-1">*</span> : null}
            </label>

            {prop.enum ? (
              <select
                id={id}
                className="form-select"
                value={String(current)}
                disabled={disabled}
                onChange={(e) => set(name, e.target.value)}
              >
                {prop.enum.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            ) : prop.type === 'integer' || prop.type === 'number' ? (
              <input
                id={id}
                type="number"
                className="form-control"
                value={String(current)}
                min={prop.minimum}
                max={prop.maximum}
                disabled={disabled}
                onChange={(e) =>
                  set(name, e.target.value === '' ? '' : Number(e.target.value))
                }
              />
            ) : (
              <input
                id={id}
                type={prop.secret ? 'password' : 'text'}
                className="form-control"
                value={String(current)}
                placeholder={prop.placeholder}
                autoComplete={prop.secret ? 'new-password' : 'off'}
                disabled={disabled}
                onChange={(e) => set(name, e.target.value)}
              />
            )}

            {prop.description || prop.help_url ? (
              <div className="form-text">
                {prop.description}
                {prop.help_url ? (
                  <>
                    {prop.description ? ' ' : null}
                    <a href={prop.help_url} target="_blank" rel="noreferrer noopener">
                      {t('common.learnMore')}
                    </a>
                  </>
                ) : null}
              </div>
            ) : null}
          </div>
        );
      })}
    </>
  );
}
