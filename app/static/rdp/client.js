import init, {
  setup,
  SessionBuilder,
  DesktopSize,
  Extension,
  DeviceEvent,
  InputTransaction,
} from './vendor/rdp_client.js';
import { setupInputHandlers } from './input.js';

const loginEl = document.getElementById('login');
const stageEl = document.getElementById('stage');
const statusEl = document.getElementById('status');
const titleEl = document.getElementById('title');
const errorEl = document.getElementById('error');
const usernameEl = document.getElementById('username');
const passwordEl = document.getElementById('password');
const connectBtn = document.getElementById('connectBtn');
const disconnectBtn = document.getElementById('disconnectBtn');
const fullBtn = document.getElementById('fullBtn');
const canvas = document.getElementById('rdp');

let session = null;
let grant = null;

function tokenFromHash() {
  const raw = (location.hash || '').replace(/^#/, '');
  const params = new URLSearchParams(raw);
  return (params.get('t') || '').trim();
}

function setStatus(text) {
  statusEl.textContent = text;
}

async function loadGrant() {
  const token = tokenFromHash();
  if (!token) {
    errorEl.textContent = 'Oturum izni yok. SERVIQ üzerinden Web bağlantısı başlatın.';
    connectBtn.disabled = true;
    return;
  }
  const res = await fetch('/rdp/bootstrap', {
    headers: { Authorization: `Bearer ${token}` },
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
  setStatus('Bağlanıyor...');
  try {
    await init();
    setup('error');
    const wsProtocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const builder = new SessionBuilder();
    builder.username(usernameEl.value.trim());
    builder.password(password);
    builder.destination(grant.destination);
    builder.proxyAddress(`${wsProtocol}//${location.host}/rdp/ws`);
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
    loginEl.style.display = 'none';
    stageEl.style.display = 'block';
    disconnectBtn.disabled = false;
    canvas.focus();
    setupInputHandlers(canvas, session, { DeviceEvent, InputTransaction });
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
    connectBtn.disabled = false;
  }
}

function cleanup() {
  session = null;
  disconnectBtn.disabled = true;
}

disconnectBtn.addEventListener('click', () => {
  if (session) {
    try { session.shutdown(); } catch (_) {}
  }
  cleanup();
});
fullBtn.addEventListener('click', () => {
  if (!document.fullscreenElement) stageEl.requestFullscreen().catch(() => {});
  else document.exitFullscreen().catch(() => {});
});
connectBtn.addEventListener('click', connect);
passwordEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') connect();
});

loadGrant().catch((err) => {
  errorEl.textContent = `${err}`;
  connectBtn.disabled = true;
});
