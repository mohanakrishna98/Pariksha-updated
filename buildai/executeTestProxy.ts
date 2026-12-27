// BuildAI function: passes a request and the user's own login on to the Pariksha backend.
// It makes no access decisions; the backend checks the login and the workspace every time.
const BACKEND = new URL(Deno.env.get('EXECUTOR_URL') || 'https://pariksha-executor.onrender.com').origin;

const headers = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type, Authorization',
  'Content-Type': 'application/json',
};

// Always HTTP 200, with the real status inside, so the page can show the backend's message.
const reply = (status: number, data: unknown) =>
  new Response(JSON.stringify({ ok: status >= 200 && status < 300, status, data }), { headers });

Deno.serve(async (req) => {
  if (req.method === 'OPTIONS') return new Response(null, { headers });

  try {
    const authorization = req.headers.get('Authorization');
    if (!authorization) return reply(401, { error: 'Please sign in' });

    const { path, method = 'GET', body } = await req.json();
    if (typeof path !== 'string') return reply(400, { error: 'This page needs updating before it can run tests' });

    const url = new URL(path, BACKEND);
    const allowed = url.pathname.startsWith('/api/v1/') || ['/run-test', '/scan'].includes(url.pathname);
    if (url.origin !== BACKEND || !allowed) return reply(400, { error: 'Unknown backend address' });

    const response = await fetch(url, {
      method,
      headers: { Authorization: authorization, 'Content-Type': 'application/json' },
      body: method === 'GET' || body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await response.text();
    return reply(response.status, text ? JSON.parse(text) : null);
  } catch (error) {
    console.error('Backend relay failed:', error);
    return reply(502, { error: 'Could not reach the Pariksha backend' });
  }
});
