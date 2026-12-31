import init, {
  setup,
  SessionBuilder,
  DesktopSize,
  Extension,
  DeviceEvent,
  InputTransaction,
} from './vendor/rdp_client.js';
import { focusRdpCanvas, setupInputHandlers } from './input.js';

const loginEl = document.getElementById('login');
const stageEl = document.getElementById('stage');
const statusEl = document.getElementById('status');
const sessionStatusEl = document.getElementById('sessionStatus');
const titleEl = document.getElementById('title');
const errorEl = document.getElementById('error');
const usernameEl = document.getElementById('username');
const passwordEl = document.getElementById('password');
const connectBtn = document.getElementById('connectBtn');
const disconnectBtn = document.getElementById('disconnectBtn');
const fullBtn = document.getElementById('fullBtn');
const togglePass = document.getElementById('togglePass');
const canvas = document.getElementById('rdp');
const loginHint = document.getElementById('loginHint');

let session = null;
let grant = null;

function hashParams() {
  const raw = (location.hash || '').replace(/^#/, '');
  return new URLSearchParams(raw);
}

function tokenFromHash() {
  return (hashParams().get('t') || '').trim();
}

function gatewayBase() {
  return (hashParams().get('h') || '').trim().replace(/\/$/, '');
}

function localProxy() {
  return location.hostname === '127.0.0.1' || location.hostname === 'localhost';
}

function apiUrl(path) {
  if (localProxy()) return path;
  const base = gatewayBase();
  return base ? `${base}${path}` : path;
}

function authHeaders(token) {
  const headers = { Authorization: `Bearer ${token}` };
  const base = gatewayBase();
  if (localProxy() && base) headers['X-Serveria-Gateway'] = base;
  return headers;
}

function wsProxyUrl() {
  const base = gatewayBase();
  if (localProxy()) {
    const wsProtocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const suffix = base ? `?h=${encodeURIComponent(base)}` : '';
    return `${wsProtocol}//${location.host}/rdp/ws${suffix}`;
  }
  if (base) {
    return `${base.replace(/^http/i, 'ws')}/rdp/ws`;
  }
  const wsProtocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${wsProtocol}//${location.host}/rdp/ws`;
}

function setStatus(text) {
  statusEl.textContent = text;
  if (sessionStatusEl) sessionStatusEl.textContent = text;
}

function showAuth() {
  document.body.classList.add('auth');
  document.body.classList.remove('session');
}

function showSession() {
  document.body.classList.remove('auth');
  document.body.classList.add('session');
}

async function loadGrant() {
  const token = tokenFromHash();
  if (!token) {
    errorEl.textContent = 'Oturum izni yok. Serveria üzerinden Web bağlantısı başlatın.';
    connectBtn.disabled = true;
    return;
  }
  const res = await fetch(apiUrl('/rdp/bootstrap'), {
    headers: authHeaders(token),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    errorEl.textContent = body.detail || 'Oturum izni geçersiz veya süresi dolmuş.';
    connectBtn.disabled = true;
    return;
  }
  grant = { ...body, token };
  usernameEl.value = body.username || '';
  const label = body.mode === 'remoteapp'
    ? `RemoteApp · ${body.remoteapp_name || body.alias || ''}`
    : 'Masaüstü';
  titleEl.textContent = `${label} · ${body.username || ''}`;
  if (body.auto_login && body.password) {
    passwordEl.value = body.password;
    loginHint.textContent = 'Kayıtlı şifre ile bağlanıyor...';
    connectBtn.disabled = true;
    connectBtn.textContent = 'Bağlanıyor';
    setStatus('Kayıtlı şifre ile bağlanıyor...');
    await connect();
  }
}

async function connect() {
  if (!grant) return;
  errorEl.textContent = '';
  const password = passwordEl.value;
  if (!password) {
    errorEl.textContent = 'Windows şifresi gerekli.';
    return;
  }
  connectBtn.disabled = true;
  connectBtn.textContent = 'Bağlanıyor';
  setStatus('Bağlanıyor...');
  try {
    await init();
    setup('error');
    const builder = new SessionBuilder();
    builder.username(usernameEl.value.trim());
    builder.password(password);
    builder.destination(grant.destination);
    builder.proxyAddress(wsProxyUrl());
    builder.authToken(grant.token);
    builder.desktopSize(new DesktopSize(1280, 720));
    builder.renderCanvas(canvas);
    builder.extension(new Extension('enable_credssp', true));
    builder.setCursorStyleCallbackContext(canvas);
    builder.setCursorStyleCallback((style) => {
      canvas.style.cursor = style || 'default';
    });
    session = await builder.connect();
    passwordEl.value = '';
    const size = session.desktopSize();
    canvas.width = size.width;
    canvas.height = size.height;
    showSession();
    disconnectBtn.disabled = false;
    canvas.focus();
    setupInputHandlers(canvas, session, { DeviceEvent, InputTransaction });
    focusRdpCanvas();
    setStatus(`Bağlı (${size.width}×${size.height})`);
    session.run().then((info) => {
      setStatus(`Oturum bitti: ${info.reason()}`);
      cleanup();
    }).catch((err) => {
      setStatus(`Hata: ${err}`);
      cleanup();
    });
  } catch (err) {
    errorEl.textContent = `${err}`;
    setStatus('Bağlantı kurulamadı');
    showAuth();
    connectBtn.disabled = false;
    connectBtn.textContent = 'Bağlan';
  }
}

function cleanup() {
  session = null;
  if (disconnectBtn) disconnectBtn.disabled = true;
}

function endSession() {
  const current = session;
  if (!current) return;
  // IronRDP shutdown RDP istemcisini düşürür; Windows oturumu logoff olmaz.
  try { current.shutdown(); } catch (_) {}
  cleanup();
}

if (disconnectBtn) {
  disconnectBtn.addEventListener('click', endSession);
}
if (fullBtn) {
  fullBtn.addEventListener('click', () => {
    if (!document.fullscreenElement) stageEl.requestFullscreen().catch(() => {});
    else document.exitFullscreen().catch(() => {});
  });
}
window.addEventListener('pagehide', endSession);
window.addEventListener('beforeunload', endSession);
window.addEventListener('unload', endSession);
window.serveriaEndRdpSession = endSession;
connectBtn.addEventListener('click', connect);
passwordEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') connect();
});
togglePass.addEventListener('click', () => {
  const hidden = passwordEl.type === 'password';
  passwordEl.type = hidden ? 'text' : 'password';
  togglePass.setAttribute('aria-label', hidden ? 'Şifreyi gizle' : 'Şifreyi göster');
});
loginEl.addEventListener('submit', (e) => {
  e.preventDefault();
  connect();
});

loadGrant().catch((err) => {
  errorEl.textContent = `${err}`;
  connectBtn.disabled = true;
});
