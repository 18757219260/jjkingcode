import Ajv2020, { type ValidateFunction } from 'ajv/dist/2020';

let sharedAjv: Ajv2020 | null = null;

export function getAjv(): Ajv2020 {
  if (!sharedAjv) {
    sharedAjv = new Ajv2020({ allErrors: false, strict: true });
  }
  return sharedAjv;
}

export function compileLazy<T>(schema: object): ValidateFunction<T> {
  let compiled: ValidateFunction<T> | null = null;
  const validator = ((data: unknown): data is T => {
    if (!compiled) {
      compiled = getAjv().compile<T>(schema);
    }
    const ok = compiled(data);
    validator.errors = compiled.errors;
    return ok;
  }) as ValidateFunction<T>;
  return validator;
}
