type Reference = { $ref?: string };

export type JsonSchemaProperty = Reference & {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: string[];
  minimum?: number;
  maximum?: number;
  secret?: boolean;
  placeholder?: string;
  help_url?: string;
  allOf?: Reference[];
};

export type JsonSchema = {
  properties?: Record<string, JsonSchemaProperty>;
  required?: string[];
  $defs?: Record<string, JsonSchemaProperty>;
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isStringList(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item: unknown) => typeof item === 'string');
}

function isProperty(value: unknown): value is JsonSchemaProperty {
  if (!isRecord(value)) return false;
  for (const key of ['type', 'title', 'description', 'placeholder', 'help_url', '$ref']) {
    if (key in value && typeof value[key] !== 'string') return false;
  }
  for (const key of ['minimum', 'maximum']) {
    if (key in value && typeof value[key] !== 'number') return false;
  }
  return (!('enum' in value) || isStringList(value.enum))
    && (!('secret' in value) || typeof value.secret === 'boolean')
    && (!('allOf' in value) || (Array.isArray(value.allOf) && value.allOf.every(
      (ref: unknown) => isRecord(ref) && (!('$ref' in ref) || typeof ref.$ref === 'string'),
    )));
}

export function isNotificationSchema(value: unknown): value is JsonSchema {
  if (!isRecord(value)) return false;
  for (const key of ['properties', '$defs']) {
    const properties = value[key];
    if (properties !== undefined && !(isRecord(properties) && Object.values(properties).every(isProperty))) return false;
  }
  return !('required' in value) || isStringList(value.required);
}
