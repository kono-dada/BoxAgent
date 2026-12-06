const DEFAULT_DECISION_MODEL = 'decision-model';
const PREVIEW_DECISION_MODEL = 'decision-model-preview';
const DEFAULT_DASHSCOPE_REGION = 'cn-beijing';
const WORKSPACE_ID = /^[a-zA-Z0-9-]{1,128}$/;
const DASHSCOPE_REGION = /^[a-z0-9]+(?:-[a-z0-9]+)+$/;
const DECISION_PROBE = {
  state: 'This is a BoxAgent connectivity test. The example color is blue.',
  questions: { probe: { type: 'noul', instructions: 'Is the example color blue?' } },
};

function aliyunWorkspaceEndpoint(config) {
  const workspace = (config.BOXAGENT_DASHSCOPE_WORKSPACE_ID || '').trim();
  const region = (config.BOXAGENT_DASHSCOPE_REGION || DEFAULT_DASHSCOPE_REGION).trim();
  if (!WORKSPACE_ID.test(workspace) || !DASHSCOPE_REGION.test(region)) return '';
  return `https://${workspace}.${region}.maas.aliyuncs.com`;
}

function decisionService(config, workspaceEndpoint) {
  let provider = (config.BOXAGENT_DECISION_PROVIDER || 'auto').trim().toLowerCase();
  if (provider === 'auto') {
    provider = config.DASHSCOPE_API_KEY && config.BOXAGENT_DASHSCOPE_WORKSPACE_ID?.trim() ? 'aliyun' : 'typesafe';
  }
  if (provider === 'aliyun') {
    if (!workspaceEndpoint || !config.DASHSCOPE_API_KEY) return null;
    return {
      url: `${workspaceEndpoint}/compatible-mode/v1/systemone`,
      key: config.DASHSCOPE_API_KEY,
      model: config.BOXAGENT_DECISION_MODEL || DEFAULT_DECISION_MODEL,
    };
  }
  if (provider === 'volcengine' && config.ARK_API_KEY) {
    return {
      url: 'https://ark.cn-beijing.volces.com/api/v1/systemone',
      key: config.ARK_API_KEY,
      model: config.BOXAGENT_ARK_MODEL || 'doubao-seed-2-1-lite-260915',
      headers: { 'ark-beta-systemone-api': 'true' },
    };
  }
  if (provider === 'typesafe' && config.TYPESAFE_API_KEY) {
    const base = (config.TYPESAFE_BASE_URL || 'https://api.typesafe.ai').replace(/\/+$/, '');
    return {
      url: `${base}/v1/systemone`, key: config.TYPESAFE_API_KEY,
      model: config.TYPESAFE_DEFAULT_MODEL || 'jev-latest',
    };
  }
  return null;
}

async function decisionFailure(response) {
  if ([408, 429].includes(response.status) || response.status >= 500)
    return { state: 'unavailable', code: 'decision_network_failed' };
  if ([401, 402, 403].includes(response.status))
    return { state: 'invalid', code: 'decision_auth_or_entitlement_failed' };
  if (response.status === 404) return { state: 'invalid', code: 'decision_model_unavailable' };

  // Read allowlisted machine codes only. Error messages can contain credentials or other data.
  const body = await response.json().catch(() => null);
  const rawCode = body?.error?.code ?? body?.code;
  const code = typeof rawCode === 'string' ? rawCode.toLowerCase() : '';
  if (['modelnotfound', 'model_not_found', 'modelunavailable', 'model_unavailable'].includes(code))
    return { state: 'invalid', code: 'decision_model_unavailable' };
  if (['accessdenied.unpurchased', 'accessdenied', 'access_denied', 'arrearage',
    'accountoverdue', 'isv.out_of_service', 'insufficient_quota', 'insufficientbalance', 'invalidapikey', 'invalid_api_key'].includes(code))
    return { state: 'invalid', code: 'decision_auth_or_entitlement_failed' };
  return { state: 'invalid', code: 'decision_response_invalid' };
}

async function checkDecision(service, request) {
  if (!service) return { state: 'missing', code: 'decision_configuration_missing' };
  try {
    const response = await request(service.url, {
      method: 'POST',
      body: JSON.stringify({ model: service.model, ...DECISION_PROBE }),
      headers: {
        Authorization: `Bearer ${service.key}`,
        'Content-Type': 'application/json',
        ...service.headers,
      },
    });
    if (response.status !== 200) return await decisionFailure(response);
    const body = await response.json().catch(() => null);
    const answer = body?.answers?.probe;
    return answer?.type === 'noul' && Number.isFinite(answer.noul) && answer.noul >= 0 && answer.noul <= 1
      ? { state: 'ready', code: '' } : { state: 'invalid', code: 'decision_response_invalid' };
  } catch {
    return { state: 'unavailable', code: 'decision_network_failed' };
  }
}

async function checkQwen(config, endpoint, request) {
  if (!config.DASHSCOPE_API_KEY || !endpoint)
    return { state: 'missing', code: 'qwen_configuration_missing' };
  try {
    const response = await request(`${endpoint}/api/v1/webrtc/realtime?model=qwen3.8-omni-flash-realtime`, {
      method: 'POST', body: '{}',
      headers: { Authorization: `Bearer ${config.DASHSCOPE_API_KEY}`, 'Content-Type': 'application/json', 'x-dashscope-rtc-transport': 'moq' },
    });
    if (!response.ok) return { state: 'invalid', code: [401, 403].includes(response.status) ? 'qwen_auth_failed' : 'qwen_service_failed' };
    const body = await response.json();
    return body?.aoqTokenForClient && body?.sid
      ? { state: 'ready', code: '' } : { state: 'invalid', code: 'qwen_response_invalid' };
  } catch {
    return { state: 'unavailable', code: 'provider_network_failed' };
  }
}

async function checkTask(config, request) {
  if ((config.BOXAGENT_TASK_PROVIDER || 'deepseek') !== 'deepseek' || !config.DEEPSEEK_API_KEY)
    return { state: 'missing', code: 'task_configuration_missing' };
  try {
    const response = await request('https://api.deepseek.com/models', {
      headers: { Authorization: `Bearer ${config.DEEPSEEK_API_KEY}` },
    });
    const body = response.ok ? await response.json() : null;
    return response.ok && Array.isArray(body?.data) ? { state: 'ready', code: '' } :
      { state: 'invalid', code: [401, 403].includes(response.status) ? 'deepseek_auth_failed' : 'task_service_failed' };
  } catch {
    return { state: 'unavailable', code: 'provider_network_failed' };
  }
}

async function validateProviders(config, { fetcher = fetch, signal } = {}) {
  const request = (url, options) => fetcher(url, {
    ...options,
    redirect: 'error',
    signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(15000)]) : AbortSignal.timeout(15000),
  });
  const endpoint = aliyunWorkspaceEndpoint(config);
  const [qwen, decision, task] = await Promise.all([
    checkQwen(config, endpoint, request),
    checkDecision(decisionService(config, endpoint), request),
    checkTask(config, request),
  ]);
  return { qwen, decision, task };
}

module.exports = { validateProviders, DEFAULT_DECISION_MODEL, PREVIEW_DECISION_MODEL, DASHSCOPE_REGION };
