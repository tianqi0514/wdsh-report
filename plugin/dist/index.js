import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { readFile, stat } from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import manifest from '../package.json' with { type: 'json' };

export const inject = ['workdshWorkbenchRegistration', 'connection', 'webServer'];
export const descriptor = manifest.workdsh.workbench;

const mount = '/apps/1212zz-writing';
const INTERNAL_HOST = '127.0.0.1';
const INTERNAL_PORT = 18912;
const MAX_UPLOAD_BYTES = 64 * 1024 * 1024; // 64 MB
const PROXY_TIMEOUT_MS = 360_000; // 6 minutes for multi-group detailed drafting & DeepSeek Reasoner calls

const distDir = path.dirname(fileURLToPath(import.meta.url));
const siteDir = path.resolve(distDir, 'site');
const backendDir = path.resolve(distDir, 'backend');
const backendScript = path.join(backendDir, 'server.py');
const dshHome = process.env.DSH_HOME || '/data/dsh';
const data1212Root = path.join(dshHome, '1212zz');

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.eot': 'application/vnd.ms-fontobject',
  '.otf': 'font/otf',
  '.txt': 'text/plain; charset=utf-8',
  '.md': 'text/markdown; charset=utf-8',
};

function resolvePythonBin() {
  const kpVenvPython = '/app/knowledge/knowledge-processing-expert/.venv/bin/python';
  if (existsSync(kpVenvPython)) return kpVenvPython;
  return 'python3';
}

function resolveMockDir() {
  const schoolSample = '丰台丽泽九年一贯制学校-全套模拟提资包';
  const bundledSchool = path.join(distDir, 'mock-intake-kit', schoolSample);
  if (existsSync(bundledSchool)) return bundledSchool;
  const prodSchool = path.join(data1212Root, 'mock-intake-kit', schoolSample);
  if (existsSync(prodSchool)) return prodSchool;
  const bundledRoot = path.join(distDir, 'mock-intake-kit');
  if (existsSync(bundledRoot)) return bundledRoot;
  return bundledSchool;
}

function redactLogText(raw) {
  return String(raw || '')
    .replace(/sk-[A-Za-z0-9_-]{8,}/g, '[REDACTED_KEY]')
    .replace(/tvly-[A-Za-z0-9_-]{8,}/g, '[REDACTED_KEY]')
    .replace(/Bearer\s+[A-Za-z0-9._-]+/gi, 'Bearer [REDACTED]')
    .replace(/((?:password|passwd|api[_-]?key|secret|token)\s*[:=]\s*)\S+/gi, '$1[REDACTED]');
}

function resolvePacksDir() {
  const prodPacks = path.join(data1212Root, 'packs');
  if (existsSync(prodPacks)) return prodPacks;
  const bundledPacks = path.join(distDir, 'packs');
  if (existsSync(bundledPacks)) return bundledPacks;
  return prodPacks;
}

function startInternalEngine() {
  let disposed = false;
  let child = null;
  let restartTimer = null;

  const launch = () => {
    if (disposed) return;
    const pythonBin = resolvePythonBin();
    const pythonPathParts = [distDir, backendDir];
    if (process.env.PYTHONPATH) pythonPathParts.push(process.env.PYTHONPATH);

    child = spawn(pythonBin, ['-B', '-u', backendScript], {
      cwd: distDir,
      env: {
        ...process.env,
        PYTHONDONTWRITEBYTECODE: '1',
        PYTHONPATH: pythonPathParts.join(':'),
        W1212_HOST: INTERNAL_HOST,
        W1212_PORT: String(INTERNAL_PORT),
        W1212_DATA_DIR: path.join(data1212Root, 'workbench'),
        W1212_PROJECTS_DIR: path.join(data1212Root, '可研项目'),
        W1212_PACKS_DIR: resolvePacksDir(),
        W1212_MOCK_DIR: resolveMockDir(),
        W1212_STATIC_DIR: siteDir,
        W1212_CREDENTIALS_PATH: path.join(dshHome, '.credentials.yaml'),
        W1212_EXPERTS_DIR: path.join(dshHome, 'storages', 'workdsh_experts'),
        W1212_SKILLS_DIR: path.join(dshHome, 'agents', 'skills'),
      },
      stdio: ['ignore', 'ignore', 'pipe'],
    });
    // Forward redacted Python stderr lines to host logs for observability without leaking secrets.
    let stderrBuf = '';
    child.stderr?.on('data', (chunk) => {
      stderrBuf += chunk.toString('utf8');
      const lines = stderrBuf.split(/\r?\n/);
      stderrBuf = lines.pop() || '';
      for (const ln of lines) {
        const clean = redactLogText(ln).trim();
        if (clean) console.error('[1212zz-py]', clean.slice(0, 600));
      }
      if (stderrBuf.length > 4096) {
        console.error('[1212zz-py]', redactLogText(stderrBuf).slice(0, 600));
        stderrBuf = '';
      }
    });
    child.on('exit', (code, signal) => {
      if (stderrBuf.trim()) {
        console.error('[1212zz-py]', redactLogText(stderrBuf).trim().slice(0, 600));
        stderrBuf = '';
      }
      if (!disposed) {
        console.error(`[1212zz-py] internal engine exited (code=${code}, signal=${signal}); restarting in 1.5s`);
      }
      child = null;
      if (!disposed) {
        restartTimer = setTimeout(launch, 1500);
      }
    });
  };

  launch();

  return () => {
    disposed = true;
    if (restartTimer) {
      clearTimeout(restartTimer);
      restartTimer = null;
    }
    const target = child;
    child = null;
    if (target) {
      let forceKillTimer = null;
      const cleanupForceTimer = () => {
        if (forceKillTimer) {
          clearTimeout(forceKillTimer);
          forceKillTimer = null;
        }
        try {
          target.stderr?.removeAllListeners();
        } catch {}
      };
      target.once('exit', cleanupForceTimer);
      target.once('error', cleanupForceTimer);
      try {
        target.kill('SIGTERM');
      } catch {
        cleanupForceTimer();
      }
      if (target.exitCode === null && target.signalCode === null) {
        forceKillTimer = setTimeout(() => {
          forceKillTimer = null;
          if (target.exitCode === null && target.signalCode === null) {
            console.error('[1212zz-py] internal engine did not exit within 3s after SIGTERM; escalating to SIGKILL');
            try {
              target.kill('SIGKILL');
            } catch {}
          }
        }, 3000);
        if (typeof forceKillTimer.unref === 'function') {
          forceKillTimer.unref();
        }
      }
    }
  };
}

function buildWeakEtag(size, mtimeMs) {
  const s = Number(size || 0).toString(16);
  const m = Math.trunc(Number(mtimeMs || 0)).toString(16);
  return `W/"${s}-${m}"`;
}

function matchesIfNoneMatch(headerVal, etag) {
  if (!headerVal || !etag) return false;
  const raw = String(headerVal).trim();
  if (!raw) return false;
  if (raw === '*') return true;
  const target = String(etag).replace(/^W\//i, '');
  return raw.split(',').some((part) => part.trim().replace(/^W\//i, '') === target);
}

async function resolveStaticFile(subPath) {
  let decoded;
  try {
    decoded = decodeURIComponent(subPath || 'index.html');
  } catch {
    return null;
  }
  const normalized = decoded.replace(/^\/+/, '') || 'index.html';
  if (normalized.includes('\0')) return null;
  const fullPath = path.resolve(siteDir, normalized);
  if (fullPath !== siteDir && !fullPath.startsWith(siteDir + path.sep)) {
    return null;
  }
  try {
    const info = await stat(fullPath);
    if (!info.isFile()) return null;
    const ext = path.extname(fullPath).toLowerCase();
    const contentType = MIME_TYPES[ext] || 'application/octet-stream';
    return { fullPath, contentType, size: info.size, mtimeMs: info.mtimeMs };
  } catch {
    return null;
  }
}

export async function apply(ctx) {
  const connection = ctx.get('connection');
  const web = ctx.get('webServer');

  ctx.effect(() => startInternalEngine(), '1212zz-writing.internal-engine');

  async function handler(req, res) {
    const end = (status, headers = {}, body = undefined) => {
      if (res.headersSent) return;
      res.writeHead(status, { 'cache-control': 'no-store', ...headers });
      res.end(body);
    };

    try {
      const rejected =
        typeof connection?.requestRejection === 'function'
          ? await connection.requestRejection(req)
          : (await connection?.admit?.(req))?.rejection;
      if (rejected !== undefined) return end(rejected);
      if (req.headers['sec-fetch-site'] === 'cross-site') return end(403);

      const parsed = new URL(req.url || '/', 'http://localhost');
      if (parsed.pathname === mount) {
        return end(308, { location: mount + '/' + parsed.search });
      }
      if (!parsed.pathname.startsWith(mount + '/')) {
        return end(404);
      }

      const subPath = parsed.pathname.slice(mount.length + 1);

      // Serve static assets dynamically from dist/site/ with ETag + 304 Not Modified negotiated caching
      if (!subPath.startsWith('api/')) {
        if (req.method !== 'GET' && req.method !== 'HEAD') {
          return end(405, { allow: 'GET, HEAD' });
        }
        const resolved = await resolveStaticFile(subPath);
        if (!resolved) {
          return end(404);
        }
        const etag = buildWeakEtag(resolved.size, resolved.mtimeMs);
        const lastModified = new Date(resolved.mtimeMs).toUTCString();
        const staticHeaders = {
          etag,
          'last-modified': lastModified,
          'cache-control': 'private, no-cache',
          vary: 'Accept-Encoding',
          'x-content-type-options': 'nosniff',
          'content-security-policy': "frame-ancestors 'self'",
        };
        if (matchesIfNoneMatch(req.headers['if-none-match'], etag)) {
          res.writeHead(304, staticHeaders);
          return res.end();
        }
        const body = await readFile(resolved.fullPath);
        res.writeHead(200, {
          ...staticHeaders,
          'content-type': resolved.contentType,
          'content-length': body.length,
        });
        return res.end(req.method === 'HEAD' ? undefined : body);
      }

      // Enforce 64 MB upload ceiling
      const declaredLength = Number(req.headers['content-length']);
      if (Number.isFinite(declaredLength) && declaredLength > MAX_UPLOAD_BYTES) {
        return end(
          413,
          { 'content-type': 'application/json; charset=utf-8' },
          JSON.stringify({ error: '上传文件超出 64MB 限制', code: 'PAYLOAD_TOO_LARGE' })
        );
      }

      // Proxy /apps/1212zz-writing/api/* (GET/POST/PATCH/PUT/DELETE, SSE streams, Plate AI command/copilot, multipart & binary docx/xlsx/zip/png)
      const upstreamPath = '/' + subPath + parsed.search;
      const lowerReqPath = parsed.pathname.toLowerCase().replace(/\/+$/, '');
      const isStreamPath =
        lowerReqPath.endsWith('/stream') ||
        lowerReqPath.endsWith('/plate-command');
      const forwardHeaders = {};
      for (const [k, v] of Object.entries(req.headers)) {
        if (v === undefined) continue;
        const lk = k.toLowerCase();
        if (lk === 'host' || lk === 'connection') continue;
        // Prevent upstream compression on SSE / Plate AI streams so chunks flush immediately
        if (isStreamPath && lk === 'accept-encoding') continue;
        forwardHeaders[k] = v;
      }
      forwardHeaders['host'] = `${INTERNAL_HOST}:${INTERNAL_PORT}`;
      forwardHeaders['connection'] = 'close';

      const proxyReq = http.request(
        {
          host: INTERNAL_HOST,
          port: INTERNAL_PORT,
          agent: false,
          method: req.method,
          path: upstreamPath,
          headers: forwardHeaders,
        },
        (proxyRes) => {
          const outHeaders = { ...proxyRes.headers };
          delete outHeaders['transfer-encoding'];
          const rawCtype = String(outHeaders['content-type'] || '').toLowerCase();
          const lowerPath = parsed.pathname.toLowerCase();
          const isSSE =
            rawCtype.includes('text/event-stream') ||
            Boolean(outHeaders['x-vercel-ai-ui-message-stream']);

          if (isSSE) {
            delete outHeaders['content-length'];
            delete outHeaders['content-encoding'];
            outHeaders['content-type'] = 'text/event-stream; charset=utf-8';
            outHeaders['cache-control'] = 'no-cache, no-transform';
            outHeaders['connection'] = 'keep-alive';
            outHeaders['x-accel-buffering'] = 'no';
            outHeaders['x-content-type-options'] = 'nosniff';
            if (res.socket && typeof res.socket.setNoDelay === 'function') {
              res.socket.setNoDelay(true);
            }
            if (!res.headersSent) {
              res.writeHead(proxyRes.statusCode || 200, outHeaders);
              if (typeof res.flushHeaders === 'function') {
                res.flushHeaders();
              }
            }
            proxyRes.on('data', (chunk) => {
              if (!res.writableEnded) {
                res.write(chunk);
                if (typeof res.flush === 'function') {
                  res.flush();
                }
              }
            });
            proxyRes.on('end', () => {
              if (!res.writableEnded) res.end();
            });
            proxyRes.on('error', () => {
              if (!res.writableEnded) res.end();
            });
            return;
          }

          if (!outHeaders['content-type']) {
            if (lowerPath.endsWith('.png')) {
              outHeaders['content-type'] = 'image/png';
            } else if (lowerPath.endsWith('/xlsx') || lowerPath.endsWith('.xlsx')) {
              outHeaders['content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
            } else if (lowerPath.endsWith('/archive-zip') || lowerPath.endsWith('.zip')) {
              outHeaders['content-type'] = 'application/zip';
            }
          }
          outHeaders['x-content-type-options'] = 'nosniff';
          if (!res.headersSent) {
            res.writeHead(proxyRes.statusCode || 502, outHeaders);
          }
          if (req.method === 'HEAD') {
            proxyRes.resume();
            res.end();
          } else {
            proxyRes.pipe(res);
          }
        }
      );

      // Cleanly abort upstream request if browser disconnects mid-stream (use res.on('close'), NOT req.on('close')!)
      res.on('close', () => {
        if (!res.writableEnded) {
          proxyReq.destroy();
        }
      });

      proxyReq.setTimeout(isStreamPath ? 600_000 : PROXY_TIMEOUT_MS, () => {
        proxyReq.destroy(new Error('upstream timeout'));
      });

      proxyReq.on('error', () => {
        if (!res.headersSent) {
          end(
            503,
            { 'content-type': 'application/json; charset=utf-8' },
            JSON.stringify({
              error: '1212zz 内部写作引擎正在初始化或请求超时，请稍后重试',
              code: 'UPSTREAM_UNAVAILABLE',
            })
          );
        } else {
          res.destroy();
        }
      });

      let receivedBytes = 0;
      req.on('data', (chunk) => {
        receivedBytes += chunk.length;
        if (receivedBytes > MAX_UPLOAD_BYTES) {
          proxyReq.destroy();
          if (!res.headersSent) {
            end(
              413,
              { 'content-type': 'application/json; charset=utf-8' },
              JSON.stringify({ error: '上传文件超出 64MB 限制', code: 'PAYLOAD_TOO_LARGE' })
            );
          }
        }
      });

      req.pipe(proxyReq);
    } catch {
      if (!res.headersSent) return end(500);
      res.destroy();
    }
  }

  ctx.effect(() => web.register({ kind: 'prefix', path: mount, handler }), '1212zz-可研智写工作台');
  await ctx.get('workdshWorkbenchRegistration').registerManaged(ctx, descriptor, manifest.name + '-page');
}
