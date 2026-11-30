import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CredentialsConfig } from 'next-auth/providers/credentials';

async function provider() {
  vi.resetModules();
  const { authOptions } = await import('./auth');
  const entry = authOptions.providers.find((item) => item.type === 'credentials');
  return entry?.options as CredentialsConfig<{ password: { label: string; type: string } }> | undefined;
}

function configure() {
  vi.stubEnv('NODE_ENV', 'development');
  vi.stubEnv('LOCAL_ADMIN_PASSWORD', 'test-local-password');
  vi.stubEnv('LOCAL_ADMIN_ORIGIN', 'http://127.0.0.1:4321');
  vi.stubEnv('ADMIN_EMAILS', 'user@example.com, Admin@example.com');
}

afterEach(() => vi.unstubAllEnvs());

describe('local admin provider', () => {
  it('enables the provider and authenticates the configured administrator', async () => {
    configure();
    const local = await provider();
    expect(local?.id).toBe('local-admin');
    expect(local?.name).toBe('Local Admin');
    expect(local?.credentials.password.type).toBe('password');
    expect(await local?.authorize({ password: 'test-local-password' }, {
      headers: { host: '127.0.0.1:4321' }, body: {}, query: {}, method: 'POST',
    })).toEqual({ id: 'admin@example.com', email: 'admin@example.com', name: 'Local Admin' });
    expect(await local?.authorize({ password: 'test-local-password' }, {
      headers: { host: '127.0.0.1:4321', 'x-forwarded-host': '127.0.0.1:4321' },
      body: {}, query: {}, method: 'POST',
    })).toMatchObject({ email: 'admin@example.com' });
  });

  it.each([
    [{ host: '127.0.0.1:4321' }, 'wrong'],
    [{ host: '127.0.0.1:4321' }, 'test-local-passwore'],
    [{ host: 'localhost:4321' }, 'test-local-password'],
    [{ host: '127.0.0.1:4321', 'x-forwarded-host': 'evil.example' }, 'test-local-password'],
    [{}, 'test-local-password'],
  ])('rejects invalid request %j', async (headers, password) => {
    configure();
    const local = await provider();
    expect(await local?.authorize({ password }, { headers, body: {}, query: {}, method: 'POST' })).toBeNull();
  });

  it.each([
    ['NODE_ENV', 'production'],
    ['LOCAL_ADMIN_PASSWORD', ''],
    ['LOCAL_ADMIN_PASSWORD', 'short'],
    ['LOCAL_ADMIN_ORIGIN', 'http://example.com:4321'],
    ['LOCAL_ADMIN_ORIGIN', 'http://127.0.0.1:4321/path'],
    ['ADMIN_EMAILS', 'user@example.com, invalid'],
  ])('is disabled for invalid %s', async (key, value) => {
    configure();
    vi.stubEnv(key, value);
    expect(await provider()).toBeUndefined();
  });
});
