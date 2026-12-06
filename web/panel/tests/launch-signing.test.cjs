const { test } = require('node:test');
const assert = require('node:assert/strict');
const {
  DEFAULT_LOCAL_SIGN_IDENTITY,
  parseCodeSigningIdentities,
  resolveSigningIdentity,
} = require('../scripts/launch.cjs');

test('parseCodeSigningIdentities parses security find-identity output', () => {
  const sample = [
    '  1) 0123456789ABCDEF0123456789ABCDEF01234567 "Apple Development: someone@example.com (TEAMID)"',
    `  2) FEDCBA9876543210FEDCBA9876543210FEDCBA98 "${DEFAULT_LOCAL_SIGN_IDENTITY}"`,
    '     2 valid identities found',
  ].join('\n');
  assert.deepEqual(parseCodeSigningIdentities(sample), [
    { sha1: '0123456789ABCDEF0123456789ABCDEF01234567', name: 'Apple Development: someone@example.com (TEAMID)' },
    { sha1: 'FEDCBA9876543210FEDCBA9876543210FEDCBA98', name: 'BoxAgent Local Dev' },
  ]);
  assert.deepEqual(parseCodeSigningIdentities('     0 valid identities found\n'), []);
});

test('resolveSigningIdentity respects BOXAGENT_SIGN_IDENTITY and BoxAgent Local Dev fallback', () => {
  const sha1 = 'FEDCBA9876543210FEDCBA9876543210FEDCBA98';
  const unrelated = { sha1: '0123456789ABCDEF0123456789ABCDEF01234567', name: 'Other Cert' };
  const localDev = { sha1, name: DEFAULT_LOCAL_SIGN_IDENTITY };

  // Explicit env matching a keychain name resolves to SHA-1.
  assert.deepEqual(
    resolveSigningIdentity({
      env: { BOXAGENT_SIGN_IDENTITY: 'Other Cert' },
      findIdentities: () => [unrelated, localDev],
    }),
    { identity: unrelated.sha1, stampKey: `${unrelated.sha1}:Other Cert` },
  );

  // Explicit env matching SHA-1 case-insensitively resolves canonically.
  assert.deepEqual(
    resolveSigningIdentity({
      env: { BOXAGENT_SIGN_IDENTITY: sha1.toLowerCase() },
      findIdentities: () => [localDev],
    }),
    { identity: sha1, stampKey: `${sha1}:${DEFAULT_LOCAL_SIGN_IDENTITY}` },
  );

  // Explicit env not found in keychain still passes through as configured.
  assert.deepEqual(
    resolveSigningIdentity({
      env: { BOXAGENT_SIGN_IDENTITY: 'Custom Identity' },
      findIdentities: () => [localDev],
    }),
    { identity: 'Custom Identity', stampKey: 'Custom Identity' },
  );

  // Explicit "-" forces ad-hoc signing even when BoxAgent Local Dev exists.
  assert.deepEqual(
    resolveSigningIdentity({
      env: { BOXAGENT_SIGN_IDENTITY: '-' },
      findIdentities: () => [localDev],
    }),
    { identity: '-', stampKey: '-' },
  );

  // Automatically picks BoxAgent Local Dev when present and env is unset.
  assert.deepEqual(
    resolveSigningIdentity({
      env: {},
      findIdentities: () => [unrelated, localDev],
    }),
    { identity: sha1, stampKey: `${sha1}:${DEFAULT_LOCAL_SIGN_IDENTITY}` },
  );

  // Ignores arbitrary unrelated certs and gracefully handles lookup errors.
  assert.deepEqual(
    resolveSigningIdentity({
      env: {},
      findIdentities: () => [unrelated],
    }),
    { identity: '-', stampKey: '-' },
  );
  assert.deepEqual(
    resolveSigningIdentity({
      env: {},
      findIdentities: () => { throw new Error('security unavailable'); },
    }),
    { identity: '-', stampKey: '-' },
  );
});
