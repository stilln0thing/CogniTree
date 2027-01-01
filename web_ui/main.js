/* main.js — WebSocket client, chat UI, tool call rendering */

'use strict';

// ── Config ──────────────────────────────────────────────────────────────────
// Derive the socket URL from the page so HTTPS/proxied deployments work too.
const WS_PROTOCOL = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
const WS_HOST     = window.location.hostname || 'localhost';
const WS_PORT     = window.location.port || '8765';
const WS_URL      = `${WS_PROTOCOL}//${WS_HOST}:${WS_PORT}/ws`;
const RECONNECT_DELAY_MS = 3000;
const THEME_KEY   = 'cognitree-theme';
const NARROW      = window.matchMedia('(max-width: 860px)');
const REDUCED     = window.matchMedia('(prefers-reduced-motion: reduce)');
const createThreadId = () => window.crypto?.randomUUID?.()
  || `thread-${Date.now()}-${Math.random().toString(36).slice(2)}`;

// ── DOM refs ─────────────────────────────────────────────────────────────────
const $ = (id) => document.getElementById(id);
const landingPage      = $('landing-page');
const chatPage         = $('chat-page');
const backToHomeBtn    = $('back-to-home-btn');
const toggleSidebarBtn = $('toggle-sidebar-btn');
const toggleCanvasBtn  = $('toggle-canvas-btn');
const closeCanvasBtn   = $('close-canvas-btn');
const newThreadBtn     = $('new-thread-btn');
const sidebar          = $('sidebar');
const scrim            = $('scrim');
const canvasPanel      = $('canvas-panel');
const messageStream    = $('message-stream');
const greeting         = $('greeting');
const promptInput      = $('prompt-input');
const sendBtn          = $('send-btn');
const jumpBtn          = $('jump-btn');
const connectionToast  = $('connection-toast');
const toastText        = $('toast-text');
const connText         = $('conn-text');
const canvasEmpty      = $('canvas-empty');
const topbarTitle      = $('topbar-title');
const threadName       = $('thread-name');

// ── State ─────────────────────────────────────────────────────────────────────
let socket          = null;
let isConnected     = false;
let isStreaming     = false;   // a turn is in flight; one turn at a time
let reconnectTimer  = null;
let toastTimer      = null;
let stickToBottom   = true;

// The assistant turn being streamed. Text and tool cards are appended in the
// order they arrive, so text after a tool call lands below its card.
let turn = null;               // { body, segments: [{ el, raw }], textEl, thinkingEl, cards }

let activeThreadId   = createThreadId();
let activeLeafNodeId = null;   // parent of the next message on the canvas
let pendingNodeId    = null;   // node created by the latest send; "done" fills its meta
let hasTitle         = false;
// Maps canvas node id -> { threadId, checkpointId } once its turn completes.
const nodeMeta = {};

// ── Small helpers ─────────────────────────────────────────────────────────────
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svgIcon(pathData, className) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  if (className) svg.setAttribute('class', className);
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', pathData);
  svg.appendChild(path);
  return svg;
}

/** Run a DOM change inside a view transition when the browser supports it. */
function withTransition(update) {
  if (!document.startViewTransition || REDUCED.matches) {
    update();
    return null;
  }
  return document.startViewTransition(update);
}
if (document.startViewTransition) document.documentElement.classList.add('vt');

// ── Theme ─────────────────────────────────────────────────────────────────────
function toggleTheme(event) {
  const root = document.documentElement;
  const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
  const rect = event.currentTarget.getBoundingClientRect();
  // The new theme is revealed as a circle growing out of the button.
  root.style.setProperty('--reveal-x', `${rect.left + rect.width / 2}px`);
  root.style.setProperty('--reveal-y', `${rect.top + rect.height / 2}px`);
  root.classList.add('theme-switching');

  const transition = withTransition(() => { root.dataset.theme = next; });
  const finish = () => root.classList.remove('theme-switching');
  if (transition) transition.finished.then(finish, finish); else finish();

  try { localStorage.setItem(THEME_KEY, next); } catch (_) { /* storage unavailable */ }
}
document.querySelectorAll('[data-theme-toggle]').forEach((btn) => btn.addEventListener('click', toggleTheme));

// ── Navigation ────────────────────────────────────────────────────────────────
function showChat() {
  withTransition(() => {
    landingPage.classList.remove('active');
    chatPage.classList.add('active');
  });
  initWebSocket();
  if (!NARROW.matches) promptInput.focus({ preventScroll: true });
}

function showLanding() {
  closeDrawer();
  withTransition(() => {
    chatPage.classList.remove('active');
    landingPage.classList.add('active');
  });
  hideToast();
}

document.querySelectorAll('[data-open-chat]').forEach((btn) => btn.addEventListener('click', showChat));
backToHomeBtn.addEventListener('click', showLanding);

// ── Sidebar & canvas ──────────────────────────────────────────────────────────
function closeDrawer() {
  chatPage.classList.remove('drawer-open');
}

toggleSidebarBtn.addEventListener('click', () => {
  if (NARROW.matches) {
    chatPage.classList.toggle('drawer-open');
  } else {
    const collapsed = sidebar.classList.toggle('collapsed');
    toggleSidebarBtn.setAttribute('aria-expanded', String(!collapsed));
  }
});
scrim.addEventListener('click', () => { closeDrawer(); closeCanvas(); });

function openCanvas() {
  closeDrawer();
  canvasPanel.classList.remove('collapsed');
  chatPage.classList.add('canvas-open');
  toggleCanvasBtn.setAttribute('aria-pressed', 'true');
}

function closeCanvas() {
  canvasPanel.classList.add('collapsed');
  chatPage.classList.remove('canvas-open');
  toggleCanvasBtn.setAttribute('aria-pressed', 'false');
}

toggleCanvasBtn.addEventListener('click', () => {
  if (canvasPanel.classList.contains('collapsed')) openCanvas(); else closeCanvas();
});
closeCanvasBtn.addEventListener('click', closeCanvas);
$('zoom-in-btn').addEventListener('click', () => window.treeCanvas.zoomBy(1.25));
$('zoom-out-btn').addEventListener('click', () => window.treeCanvas.zoomBy(0.8));
$('zoom-fit-btn').addEventListener('click', () => window.treeCanvas.fit(true));

document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape' || !chatPage.classList.contains('active')) return;
  if (chatPage.classList.contains('drawer-open')) closeDrawer();
  else if (NARROW.matches && !canvasPanel.classList.contains('collapsed')) closeCanvas();
});

// ── New thread ────────────────────────────────────────────────────────────────
newThreadBtn.addEventListener('click', resetChat);

function resetChat() {
  activeThreadId   = createThreadId();
  activeLeafNodeId = null;
  pendingNodeId    = null;
  turn             = null;
  hasTitle         = false;
  setStreaming(false);
  Object.keys(nodeMeta).forEach((key) => delete nodeMeta[key]);

  messageStream.replaceChildren(greeting);
  greeting.hidden = false;
  // Replay the greeting's entrance.
  greeting.classList.remove('enter');
  void greeting.offsetWidth;
  greeting.classList.add('enter');

  setTitle('New conversation');
  window.treeCanvas.reset();
  canvasEmpty.classList.remove('hidden');
  stickToBottom = true;
  updateJumpBtn();
  closeDrawer();
  promptInput.focus({ preventScroll: true });
}

function setTitle(text) {
  topbarTitle.textContent = text;
  threadName.textContent = text;
}

// ── Suggestions ───────────────────────────────────────────────────────────────
document.querySelectorAll('.suggestion-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    const prompt = btn.getAttribute('data-prompt');
    if (!prompt) return;
    if (!isConnected) {
      // Keep the prompt instead of dropping it, so it can be sent once connected.
      promptInput.value = prompt;
      resizeInput();
      updateSendBtn();
      showToast('Still connecting. Your prompt is ready to send.', 'error', 3000);
      return;
    }
    sendMessage(prompt);
  });
});

// ── Composer ──────────────────────────────────────────────────────────────────
function resizeInput() {
  promptInput.style.height = 'auto';
  promptInput.style.height = `${Math.min(promptInput.scrollHeight, 200)}px`;
}

promptInput.addEventListener('input', () => { resizeInput(); updateSendBtn(); });
promptInput.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    sendMessage();
  }
});
sendBtn.addEventListener('click', () => sendMessage());

function updateSendBtn() {
  sendBtn.disabled = promptInput.value.trim() === '' || !isConnected || isStreaming;
  sendBtn.classList.toggle('busy', isStreaming);
}

function setStreaming(value) {
  isStreaming = value;
  chatPage.classList.toggle('is-streaming', value);
  updateSendBtn();
}

// ── Scrolling ─────────────────────────────────────────────────────────────────
function nearBottom() {
  return messageStream.scrollHeight - messageStream.scrollTop - messageStream.clientHeight < 96;
}

function updateJumpBtn() {
  jumpBtn.classList.toggle('show', !stickToBottom);
}

messageStream.addEventListener('scroll', () => {
  stickToBottom = nearBottom();
  updateJumpBtn();
}, { passive: true });

/** Follow new content only while the reader is already at the bottom. */
function scrollToBottom(force = false) {
  if (force) stickToBottom = true;
  if (!stickToBottom) return;
  messageStream.scrollTop = messageStream.scrollHeight;
  updateJumpBtn();
}

jumpBtn.addEventListener('click', () => {
  stickToBottom = true;
  messageStream.scrollTo({ top: messageStream.scrollHeight, behavior: REDUCED.matches ? 'auto' : 'smooth' });
  updateJumpBtn();
});

// ── Toast & connection status ─────────────────────────────────────────────────
function showToast(text, state = 'default', duration = 3000) {
  clearTimeout(toastTimer);
  toastText.textContent = text;
  connectionToast.className = `toast show ${state}`;
  if (duration > 0) toastTimer = setTimeout(hideToast, duration);
}

function hideToast() {
  clearTimeout(toastTimer);
  connectionToast.classList.remove('show');
}

function setConnection(state) {
  // idle | connecting | online | offline — styles hang off body[data-conn].
  document.body.dataset.conn = state;
  connText.textContent = {
    idle: 'Not connected',
    connecting: 'Connecting',
    online: 'Connected',
    offline: 'Reconnecting',
  }[state];
}

// ── WebSocket ─────────────────────────────────────────────────────────────────
function initWebSocket() {
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) return;
  clearTimeout(reconnectTimer);

  if (document.body.dataset.conn !== 'offline') {
    setConnection('connecting');
    showToast('Connecting to the server', 'default', 0);
  }

  socket = new WebSocket(WS_URL);

  socket.onopen = () => {
    isConnected = true;
    setConnection('online');
    updateSendBtn();
    showToast('Connected', 'connected', 2000);
  };

  socket.onmessage = (event) => {
    try {
      handleServerMessage(JSON.parse(event.data));
    } catch (err) {
      console.warn('[CogniTree] Message parse error:', err);
    }
  };

  socket.onclose = () => {
    const wasStreaming = isStreaming;
    isConnected = false;
    setConnection('offline');
    if (wasStreaming) onError('The connection dropped before this turn finished.');
    updateSendBtn();
    if (chatPage.classList.contains('active')) showToast('Disconnected. Reconnecting', 'error', 0);
    reconnectTimer = setTimeout(initWebSocket, RECONNECT_DELAY_MS);
  };

  socket.onerror = (err) => {
    console.error('[CogniTree] WebSocket error:', err);
  };
}

// ── Message handling ──────────────────────────────────────────────────────────
function handleServerMessage(data) {
  switch (data.type) {
    case 'token':
      onToken(data.content || '');
      break;
    case 'tool_start':
      // payload: { name, args, call_id }
      onToolStart(data.payload || {});
      break;
    case 'tool_done':
      // payload: { name, result, call_id, error }
      onToolEnd(data.payload || {});
      break;
    case 'done':
      onDone(data);
      break;
    case 'error':
      onError(data.message || (typeof data.payload === 'string' ? data.payload : JSON.stringify(data.payload)) || 'Unknown error');
      break;
    case 'pong':
      break;
    default:
      console.log('[CogniTree] Unhandled message type:', data.type, data);
  }
}

function onToken(text) {
  ensureTurn();
  clearThinking();
  if (!turn.textEl) {
    const bubble = el('div', 'msg-text streaming');
    turn.body.appendChild(bubble);
    turn.textEl = bubble;
    turn.segments.push({ el: bubble, raw: '' });
  }
  const segment = turn.segments[turn.segments.length - 1];
  // Accumulate raw text; markdown is rendered when the turn completes.
  segment.raw += text;
  segment.el.textContent = segment.raw;
  scrollToBottom();
}

function onToolStart(payload) {
  const toolName  = payload.name || 'unknown_tool';
  const toolInput = payload.args ? JSON.stringify(payload.args, null, 2) : '';
  const cardKey   = payload.call_id || toolName;

  ensureTurn();
  clearThinking();
  closeTextSegment();

  const card = buildToolCard(toolName, toolInput);
  turn.body.appendChild(card.el);
  turn.cards[cardKey] = card;
  scrollToBottom();
}

function onToolEnd(payload) {
  if (!turn) return;
  const toolName = payload.name || 'unknown_tool';
  const cardKey  = payload.call_id || toolName;
  const output   = payload.result ?? payload.output ?? '';
  const isError  = payload.error === true;

  const card = turn.cards[cardKey];
  if (card) {
    card.setStatus(isError ? 'error' : 'done');
    if (output) card.setOutput(typeof output === 'string' ? output : JSON.stringify(output, null, 2));
    delete turn.cards[cardKey];
  }
  scrollToBottom();
}

function onDone(data) {
  if (turn) {
    clearThinking();
    turn.segments.forEach((segment) => {
      segment.el.classList.remove('streaming');
      if (!segment.raw) { segment.el.remove(); return; }
      segment.el.classList.add('rendered');
      segment.el.innerHTML = renderMarkdown(segment.raw);
    });
    // A tool that never reported back is no longer running once the turn ends.
    Object.values(turn.cards).forEach((card) => card.setStatus('done'));
  }

  // Record the real LangGraph checkpoint for this node so it can be branched later.
  if (pendingNodeId && data) {
    nodeMeta[pendingNodeId] = {
      threadId: data.thread_id || activeThreadId,
      checkpointId: data.checkpoint_id || null,
    };
    activeLeafNodeId = pendingNodeId;
  }

  turn = null;
  pendingNodeId = null;
  setStreaming(false);
  scrollToBottom();
}

function onError(message) {
  ensureTurn();
  clearThinking();
  closeTextSegment();
  Object.values(turn.cards).forEach((card) => card.setStatus('error'));
  turn.body.appendChild(el('div', 'msg-error', message));
  turn = null;
  pendingNodeId = null;
  setStreaming(false);
  scrollToBottom();
}

// ── Turn DOM ──────────────────────────────────────────────────────────────────
function clearThinking() {
  if (turn && turn.thinkingEl) {
    turn.thinkingEl.remove();
    turn.thinkingEl = null;
  }
}

function closeTextSegment() {
  if (turn && turn.textEl) {
    turn.textEl.classList.remove('streaming');
    turn.textEl = null;
  }
}

function ensureTurn() {
  if (turn) return;
  hideGreeting();

  const msg = el('div', 'msg assistant');
  const body = el('div', 'msg-body');
  // Shown until the first token or tool call arrives.
  const thinking = el('div', 'msg-thinking', 'Thinking');
  body.appendChild(thinking);
  msg.appendChild(body);
  messageStream.appendChild(msg);

  turn = { body, segments: [], textEl: null, thinkingEl: thinking, cards: {} };
  scrollToBottom();
}

function hideGreeting() {
  if (!greeting.hidden) greeting.hidden = true;
}

function appendUserMessage(text) {
  hideGreeting();
  const msg = el('div', 'msg user');
  msg.appendChild(el('div', 'msg-bubble', text));
  messageStream.appendChild(msg);
}

function buildToolCard(toolName, inputText) {
  const card = el('div', 'tool-card');
  card.dataset.status = 'running';

  const header = el('button', 'tool-head');
  header.type = 'button';
  header.setAttribute('aria-expanded', 'false');
  const statusDot = el('span', 'tool-dot');
  const nameEl = el('span', 'tool-name', toolName);
  const statusEl = el('span', 'tool-status', 'running');
  header.append(statusDot, nameEl, statusEl, svgIcon('M6 9l6 6 6-6', 'tool-chevron'));

  // The grid wrapper animates height from 0 to auto.
  const wrap = el('div', 'tool-body-wrap');
  const body = el('div', 'tool-body');
  if (inputText) {
    body.append(el('span', 'tool-label', 'Input'), el('pre', 'tool-pre', inputText));
  }
  const outputLabel = el('span', 'tool-label', 'Output');
  const outputEl = el('pre', 'tool-pre');
  outputLabel.hidden = true;
  outputEl.hidden = true;
  body.append(outputLabel, outputEl);
  wrap.appendChild(body);

  header.addEventListener('click', () => {
    const expanded = card.classList.toggle('expanded');
    header.setAttribute('aria-expanded', String(expanded));
  });

  card.append(header, wrap);

  return {
    el: card,
    setStatus(status) {
      card.dataset.status = status;
      statusEl.textContent = status;
    },
    setOutput(text) {
      outputEl.textContent = text;
      outputLabel.hidden = false;
      outputEl.hidden = false;
    },
  };
}

// ── Minimal, safe markdown renderer ───────────────────────────────────────────
// Escapes HTML first, then applies a small subset: fenced code, inline code,
// bold, headings, bullet lists, bare links and line breaks. XSS-safe.
function escapeHtml(text) {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function renderInline(text) {
  return text
    .replace(/`([^`]+)`/g, '<code class="md-inline">$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(
      /https?:\/\/(?:(?!&quot;|&#39;|&lt;|&gt;)[^\s])+/g,
      (url) => {
        const trimmed = url.replace(/[.,;:!?)]+$/, '');
        return `<a href="${trimmed}" target="_blank" rel="noopener noreferrer">${trimmed}</a>${url.slice(trimmed.length)}`;
      }
    );
}

function renderBlocks(text) {
  const out = [];
  let list = [];
  let para = [];
  const flushList = () => { if (list.length) { out.push(`<ul>${list.map((i) => `<li>${i}</li>`).join('')}</ul>`); list = []; } };
  const flushPara = () => { if (para.length) { out.push(`<p>${para.join('<br>')}</p>`); para = []; } };

  text.split('\n').forEach((line) => {
    const bullet = line.match(/^\s*[-*]\s+(.+)$/);
    const heading = line.match(/^(#{1,3})\s+(.+)$/);
    if (bullet) {
      flushPara();
      list.push(renderInline(bullet[1]));
    } else if (heading) {
      flushPara(); flushList();
      out.push(`<h${heading[1].length === 3 ? 4 : 3}>${renderInline(heading[2])}</h${heading[1].length === 3 ? 4 : 3}>`);
    } else if (line.trim() === '') {
      flushPara(); flushList();
    } else {
      flushList();
      para.push(renderInline(line));
    }
  });
  flushPara(); flushList();
  return out.join('');
}

function renderMarkdown(raw) {
  return escapeHtml(raw).split(/```/).map((part, index) => {
    if (index % 2 === 0) return renderBlocks(part);
    // Fenced code block: drop an optional language line, keep the code.
    const newline = part.indexOf('\n');
    const code = newline >= 0 ? part.slice(newline + 1) : part;
    return `<pre class="md-code"><code>${code.replace(/\n$/, '')}</code></pre>`;
  }).join('');
}

// ── Send message ──────────────────────────────────────────────────────────────
function sendMessage(overrideText, options = {}) {
  const text         = (typeof overrideText === 'string') ? overrideText.trim() : promptInput.value.trim();
  const threadId     = options.threadId || activeThreadId;
  const branchFrom   = options.branchFrom || null;
  const parentNodeId = (options.parentNodeId !== undefined) ? options.parentNodeId : activeLeafNodeId;

  if (!text || !isConnected || isStreaming) return false;

  appendUserMessage(text);
  if (!hasTitle) {
    setTitle(text);
    hasTitle = true;
  }

  // Add a node to the decision canvas. Its checkpoint id is filled in by the
  // "done" event once the turn completes (see onDone).
  const nodeId = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
  window.treeCanvas.addNode(nodeId, text, parentNodeId);
  canvasEmpty.classList.add('hidden');

  pendingNodeId  = nodeId;
  activeThreadId = threadId;
  turn = null;
  setStreaming(true);
  ensureTurn();

  const payload = { type: 'chat', prompt: text, thread_id: threadId };
  if (branchFrom) payload.branch_from = branchFrom;
  socket.send(JSON.stringify(payload));

  // Only clear the main textarea if this was a normal (typed) send.
  if (typeof overrideText !== 'string') {
    promptInput.value = '';
    resizeInput();
    updateSendBtn();
  }
  scrollToBottom(true);
  return true;
}

// ── Time-travel: a canvas node was selected (called by tree.js) ───────────────
window.onNodeSelect = (node) => {
  const meta = nodeMeta[node.id];
  if (!meta || !meta.checkpointId) {
    showToast('This turn has no saved checkpoint yet. Wait for it to finish.', 'error', 3500);
    return;
  }

  // Each branch gets its own fresh LangGraph thread, seeded from the chosen checkpoint.
  const branchThreadId = `branch-${node.id}-${Date.now()}`;

  const msg = el('div', 'msg assistant');
  const card = el('form', 'branch-card');
  const head = el('div', 'branch-head');
  head.append(svgIcon('M12 7v4M12 11c0 3.5-5 2.5-5 6M12 11c0 3.5 5 2.5 5 6', 'branch-icon'), el('span', '', 'Branching from'));
  const quote = el('p', 'branch-quote', node.label || '');
  const row = el('div', 'branch-row');
  const input = el('input', 'branch-input');
  input.type = 'text';
  input.placeholder = 'Ask something from this checkpoint';
  input.setAttribute('aria-label', 'Prompt for the new branch');
  const button = el('button', 'btn btn-solid btn-sm', 'Branch');
  button.type = 'submit';
  row.append(input, button);
  card.append(head, quote, row);
  msg.appendChild(card);
  messageStream.appendChild(msg);
  scrollToBottom(true);
  if (NARROW.matches) closeCanvas();
  input.focus({ preventScroll: true });

  card.addEventListener('submit', (event) => {
    event.preventDefault();
    const sent = sendMessage(input.value, {
      threadId: branchThreadId,
      parentNodeId: node.id,
      branchFrom: { thread_id: meta.threadId, checkpoint_id: meta.checkpointId },
    });
    if (!sent) {
      if (input.value.trim()) showToast(isStreaming ? 'Wait for the current turn to finish.' : 'Not connected yet.', 'error', 2500);
      return;
    }
    // The fork is made; the card becomes a plain marker in the transcript.
    input.disabled = true;
    button.disabled = true;
    card.classList.add('used');
  });
};

// ── Init ──────────────────────────────────────────────────────────────────────
greeting.classList.add('enter');
updateSendBtn();
