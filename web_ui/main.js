/* main.js — WebSocket client, chat UI, tool call rendering */

'use strict';

// ── Config ──────────────────────────────────────────────────────────────────
// Derive the socket URL from the page so HTTPS/proxied deployments work too.
const WS_PROTOCOL = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
const WS_HOST     = window.location.hostname || 'localhost';
const WS_PORT     = window.location.port || '8765';
const WS_URL      = `${WS_PROTOCOL}//${WS_HOST}:${WS_PORT}/ws`;
const createThreadId = () => window.crypto?.randomUUID?.()
  || `thread-${Date.now()}-${Math.random().toString(36).slice(2)}`;
let THREAD_ID = createThreadId();
const RECONNECT_DELAY_MS = 3000;

// ── DOM refs ─────────────────────────────────────────────────────────────────
const landingPage     = document.getElementById('landing-page');
const chatPage        = document.getElementById('chat-page');
const startConvoBtn   = document.getElementById('start-convo-btn');
const backToHomeBtn   = document.getElementById('back-to-home-btn');
const toggleSidebarBtn = document.getElementById('toggle-sidebar-btn');
const toggleCanvasBtn  = document.getElementById('toggle-canvas-btn');
const closeCanvasBtn   = document.getElementById('close-canvas-btn');
const newThreadBtn     = document.getElementById('new-thread-btn');
const sidebar          = document.getElementById('sidebar');
const canvasPanel      = document.getElementById('canvas-panel');
const messageStream    = document.getElementById('message-stream');
const greeting         = document.getElementById('greeting');
const promptInput      = document.getElementById('prompt-input');
const sendBtn          = document.getElementById('send-btn');
const connectionToast  = document.getElementById('connection-toast');
const toastText        = document.getElementById('toast-text');
const canvasEmpty      = document.getElementById('canvas-empty');

// ── State ─────────────────────────────────────────────────────────────────────
let socket              = null;
let isConnected         = false;
let currentAssistantEl  = null;   // The .msg-bubble div being streamed into
let currentThinkingEl   = null;   // Animated dots shown before the first token
let currentAssistantRaw = '';     // Raw markdown accumulated for the active bubble
let currentToolCards    = {};     // keyed by tool call id, value is {card, bodyEl, statusEl}
let greetingVisible     = true;
// Tracks active thread and the leaf node used as the parent of the next message.
let activeThreadId      = THREAD_ID;
let activeLeafNodeId    = null;
// Maps canvas node id -> { threadId, checkpointId } once its turn completes.
const nodeMeta          = {};
// The node created by the most recent send; the matching "done" event fills its meta.
let pendingNodeId       = null;

// ── Navigation ────────────────────────────────────────────────────────────────
function showChat() {
  landingPage.classList.remove('active');
  landingPage.style.display = 'none';
  chatPage.classList.add('active');
  chatPage.style.display = 'flex';
  initWebSocket();
}

function showLanding() {
  chatPage.classList.remove('active');
  chatPage.style.display = 'none';
  landingPage.style.display = 'block';
  landingPage.classList.add('active');
}

startConvoBtn.addEventListener('click', showChat);
backToHomeBtn.addEventListener('click', showLanding);

// ── Sidebar & Canvas toggles ──────────────────────────────────────────────────
toggleSidebarBtn.addEventListener('click', () => sidebar.classList.toggle('collapsed'));

function openCanvas() {
  canvasPanel.classList.remove('collapsed');
}

function closeCanvas() {
  canvasPanel.classList.add('collapsed');
}

toggleCanvasBtn.addEventListener('click', openCanvas);
closeCanvasBtn.addEventListener('click', closeCanvas);

// ── New Thread ────────────────────────────────────────────────────────────────
newThreadBtn.addEventListener('click', resetChat);

function resetChat() {
  THREAD_ID = createThreadId();
  messageStream.innerHTML = '';
  messageStream.appendChild(greeting);
  greeting.style.display = '';
  greetingVisible = true;
  currentAssistantEl = null;
  currentThinkingEl = null;
  currentAssistantRaw = '';
  currentToolCards = {};
  // Reset branch tracking so the new thread starts fresh
  activeThreadId   = THREAD_ID;
  activeLeafNodeId = null;
  pendingNodeId    = null;
  Object.keys(nodeMeta).forEach((key) => delete nodeMeta[key]);
  if (window.treeCanvas) window.treeCanvas.reset();
  if (canvasEmpty) canvasEmpty.style.display = '';
}

// ── Suggestion buttons ────────────────────────────────────────────────────────
document.querySelectorAll('.suggestion-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    const prompt = btn.getAttribute('data-prompt');
    if (prompt) {
      promptInput.value = prompt;
      updateSendBtn();
      sendMessage();
    }
  });
});

// ── Input auto-resize & send button state ─────────────────────────────────────
promptInput.addEventListener('input', () => {
  promptInput.style.height = 'auto';
  promptInput.style.height = Math.min(promptInput.scrollHeight, 200) + 'px';
  updateSendBtn();
});

promptInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    sendMessage();
  }
});

sendBtn.addEventListener('click', () => sendMessage());

function updateSendBtn() {
  sendBtn.disabled = promptInput.value.trim() === '' || !isConnected;
}

// ── Toast ─────────────────────────────────────────────────────────────────────
function showToast(text, state = 'default', duration = 3000) {
  toastText.textContent = text;
  connectionToast.className = `connection-toast show ${state}`;
  if (duration > 0) {
    setTimeout(() => {
      connectionToast.classList.remove('show');
    }, duration);
  }
}

// ── WebSocket ─────────────────────────────────────────────────────────────────
function initWebSocket() {
  if (socket && socket.readyState === WebSocket.OPEN) return;

  showToast('Connecting to server...', 'default', 0);

  socket = new WebSocket(WS_URL);

  socket.onopen = () => {
    isConnected = true;
    updateSendBtn();
    showToast('Connected to CogniTree', 'connected', 2500);
    console.log('[CogniTree] WebSocket connected.');
  };

  socket.onmessage = (event) => {
    try {
      handleServerMessage(JSON.parse(event.data));
    } catch (err) {
      console.warn('[CogniTree] Message parse error:', err);
    }
  };

  socket.onclose = () => {
    isConnected = false;
    updateSendBtn();
    showToast('Disconnected — reconnecting...', 'error', 0);
    console.warn('[CogniTree] WebSocket closed. Reconnecting in', RECONNECT_DELAY_MS, 'ms...');
    setTimeout(initWebSocket, RECONNECT_DELAY_MS);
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

    default:
      console.log('[CogniTree] Unhandled message type:', data.type, data);
  }
}

function onToken(text) {
  ensureAssistantBubble();
  clearThinking();
  // Accumulate raw text; render markdown when the turn completes.
  currentAssistantRaw += text;
  currentAssistantEl.textContent = currentAssistantRaw;
  scrollToBottom();
}

function onToolStart(payload) {
  const toolName  = payload.name || 'unknown_tool';
  // Backend sends `args` for tool input
  const toolInput = payload.args ? JSON.stringify(payload.args, null, 2) : '';
  const cardKey   = payload.call_id || toolName;

  ensureAssistantBubble();
  clearThinking();

  const card = buildToolCard(toolName, toolInput, 'running');
  currentAssistantEl.parentElement.appendChild(card.el);

  currentToolCards[cardKey] = card;
  scrollToBottom();
}

function onToolEnd(payload) {
  const toolName = payload.name || 'unknown_tool';
  const cardKey  = payload.call_id || toolName;
  // Backend sends `result` for tool output
  const output   = payload.result ?? payload.output ?? '';
  const isError  = payload.error === true;

  const card = currentToolCards[cardKey];
  if (card) {
    card.statusEl.textContent = isError ? 'error' : 'done';
    card.statusEl.className   = `tool-card-status ${isError ? 'error' : 'done'}`;
    if (output) {
      card.bodyEl.textContent = typeof output === 'string' ? output : JSON.stringify(output, null, 2);
    }
    delete currentToolCards[cardKey];
  }
  scrollToBottom();
}

function onDone(data) {
  clearThinking();
  // Render accumulated markdown once streaming is complete.
  if (currentAssistantEl && currentAssistantRaw) {
    currentAssistantEl.classList.add('rendered');
    currentAssistantEl.innerHTML = renderMarkdown(currentAssistantRaw);
  }

  // Record the real LangGraph checkpoint for this node so it can be branched later.
  if (pendingNodeId && data) {
    nodeMeta[pendingNodeId] = {
      threadId: data.thread_id || activeThreadId,
      checkpointId: data.checkpoint_id || null,
    };
    activeLeafNodeId = pendingNodeId;
  }

  currentAssistantEl = null;
  currentAssistantRaw = '';
  pendingNodeId = null;
  scrollToBottom();
}

function onError(message) {
  ensureAssistantBubble();
  clearThinking();
  const errEl = document.createElement('div');
  errEl.style.cssText = 'margin-top:.5rem;padding:.5rem .75rem;border-radius:8px;background:rgba(248,113,113,.1);border:1px solid rgba(248,113,113,.25);color:#f87171;font-size:.8125rem;font-family:var(--font-mono)';
  errEl.textContent = `Error: ${message}`;
  currentAssistantEl.parentElement.appendChild(errEl);
  currentAssistantEl = null;
  currentAssistantRaw = '';
  pendingNodeId = null;
  scrollToBottom();
}

// ── DOM helpers ───────────────────────────────────────────────────────────────
function clearThinking() {
  if (currentThinkingEl) {
    currentThinkingEl.remove();
    currentThinkingEl = null;
  }
}

function ensureAssistantBubble() {
  if (currentAssistantEl) return;
  hideGreeting();

  const group = document.createElement('div');
  group.className = 'msg-group';

  const row = document.createElement('div');
  row.className = 'msg-row assistant';

  const avatar = document.createElement('div');
  avatar.className = 'msg-avatar assistant';
  avatar.textContent = 'CT';

  const body = document.createElement('div');
  body.className = 'msg-body';

  const bubble = document.createElement('div');
  bubble.className = 'msg-bubble';

  // Show thinking dots until the first token/tool arrives (cleared by clearThinking).
  const thinking = document.createElement('div');
  thinking.className = 'msg-thinking';
  thinking.innerHTML = '<span></span><span></span><span></span>';
  bubble.appendChild(thinking);

  body.appendChild(bubble);
  row.appendChild(avatar);
  row.appendChild(body);
  group.appendChild(row);
  messageStream.appendChild(group);

  currentThinkingEl = thinking;
  currentAssistantEl = bubble;
  currentAssistantRaw = '';
  scrollToBottom();
}

// ── Minimal, safe markdown renderer ───────────────────────────────────────────
// Escapes HTML first, then applies a small subset: fenced code, inline code,
// bold, headings, and line breaks. Good enough for chat output, XSS-safe.
function escapeHtml(text) {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function renderMarkdown(raw) {
  const escaped = escapeHtml(raw);
  const parts = escaped.split(/```/);
  let html = '';
  parts.forEach((part, index) => {
    if (index % 2 === 1) {
      // Fenced code block: drop an optional language line, keep the code.
      const newline = part.indexOf('\n');
      const code = newline >= 0 ? part.slice(newline + 1) : part;
      html += `<pre class="md-code"><code>${code.replace(/\n$/, '')}</code></pre>`;
    } else {
      let text = part
        .replace(/`([^`]+)`/g, '<code class="md-inline">$1</code>')
        .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
        .replace(/^###\s+(.+)$/gm, '<h4>$1</h4>')
        .replace(/^##\s+(.+)$/gm, '<h3>$1</h3>')
        .replace(/^#\s+(.+)$/gm, '<h3>$1</h3>');
      html += text.replace(/\n/g, '<br>');
    }
  });
  return html;
}

function buildToolCard(toolName, inputText, initialStatus) {
  const card = document.createElement('div');
  card.className = 'tool-card';

  const header = document.createElement('div');
  header.className = 'tool-card-header';

  header.innerHTML = `
    <svg class="tool-card-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>
    </svg>
  `;

  const nameEl = document.createElement('span');
  nameEl.className = 'tool-card-name';
  nameEl.textContent = toolName;

  const statusEl = document.createElement('span');
  statusEl.className = `tool-card-status ${initialStatus}`;
  statusEl.textContent = initialStatus;

  const toggleEl = document.createElement('svg');
  toggleEl.className = 'tool-card-toggle';
  toggleEl.setAttribute('width', '14');
  toggleEl.setAttribute('height', '14');
  toggleEl.setAttribute('viewBox', '0 0 24 24');
  toggleEl.setAttribute('fill', 'none');
  toggleEl.setAttribute('stroke', 'currentColor');
  toggleEl.setAttribute('stroke-width', '2');
  toggleEl.innerHTML = '<polyline points="6 9 12 15 18 9"/>';

  header.appendChild(nameEl);
  header.appendChild(statusEl);
  header.appendChild(toggleEl);

  const body = document.createElement('div');
  body.className = 'tool-card-body';
  if (inputText) body.textContent = inputText;

  header.addEventListener('click', () => card.classList.toggle('expanded'));

  card.appendChild(header);
  card.appendChild(body);

  return { el: card, bodyEl: body, statusEl };
}

function hideGreeting() {
  if (greetingVisible) {
    greeting.style.display = 'none';
    greetingVisible = false;
  }
}

function appendUserMessage(text) {
  hideGreeting();

  const group = document.createElement('div');
  group.className = 'msg-group';

  const row = document.createElement('div');
  row.className = 'msg-row user';

  const avatar = document.createElement('div');
  avatar.className = 'msg-avatar user';
  avatar.textContent = 'U';

  const body = document.createElement('div');
  body.className = 'msg-body';

  const bubble = document.createElement('div');
  bubble.className = 'msg-bubble';
  bubble.textContent = text;

  body.appendChild(bubble);
  row.appendChild(avatar);
  row.appendChild(body);
  group.appendChild(row);
  messageStream.appendChild(group);
}

function scrollToBottom() {
  messageStream.scrollTop = messageStream.scrollHeight;
}

// ── Send message ──────────────────────────────────────────────────────────────
function sendMessage(overrideText, options = {}) {
  const text         = (typeof overrideText === 'string') ? overrideText : promptInput.value.trim();
  const threadId     = options.threadId || activeThreadId;
  const branchFrom   = options.branchFrom || null;
  const parentNodeId = (options.parentNodeId !== undefined) ? options.parentNodeId : activeLeafNodeId;

  if (!text || !isConnected) return;

  appendUserMessage(text);

  // Add a node to the decision tree canvas. The real checkpoint id is filled in
  // by the "done" event once the turn completes (see onDone).
  let nodeId = null;
  if (window.treeCanvas) {
    nodeId = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    window.treeCanvas.addNode(nodeId, text, parentNodeId);
    if (canvasEmpty) canvasEmpty.style.display = 'none';
  }

  pendingNodeId      = nodeId;
  activeThreadId     = threadId;
  currentAssistantEl = null;
  currentAssistantRaw = '';
  clearThinking();

  const payload = { type: 'chat', prompt: text, thread_id: threadId };
  if (branchFrom) payload.branch_from = branchFrom;
  socket.send(JSON.stringify(payload));

  // Only clear the main textarea if this was a normal (non-branch) send
  if (typeof overrideText !== 'string') {
    promptInput.value = '';
    promptInput.style.height = 'auto';
    updateSendBtn();
  }
  scrollToBottom();
}

// ── Time-travel node click callback (called by tree.js) ──────────────────────
window.onNodeSelect = (node) => {
  const meta = nodeMeta[node.id];
  if (!meta || !meta.checkpointId) {
    showToast('This turn has no saved checkpoint yet — wait for it to finish.', 'error', 3500);
    return;
  }

  // Each branch gets its own fresh LangGraph thread, seeded from the chosen checkpoint.
  const branchThreadId = `branch-${node.id}-${Date.now()}`;
  const safeLabel = escapeHtml(node.label || '');

  const group = document.createElement('div');
  group.className = 'msg-group';

  const row = document.createElement('div');
  row.className = 'msg-row assistant';

  const avatar = document.createElement('div');
  avatar.className = 'msg-avatar assistant';
  avatar.textContent = 'CT';

  const body = document.createElement('div');
  body.className = 'msg-body';

  const ttCard = document.createElement('div');
  ttCard.className = 'timetravel-card';
  const inputId = `branch-input-${node.id}`;
  const buttonId = `branch-send-${node.id}`;
  ttCard.innerHTML = `
    <strong>&#9203; Time-traveled</strong> to checkpoint: "${safeLabel}"<br>
    <span style="opacity:.7;font-size:.75rem">Branching on thread <code>${escapeHtml(branchThreadId)}</code> &mdash; type a new prompt below to fork from this state.</span><br><br>
    <div style="display:flex;gap:.5rem;margin-top:.5rem">
      <input
        id="${inputId}"
        type="text"
        placeholder="Ask something from this checkpoint..."
        style="flex:1;padding:.45rem .75rem;border-radius:8px;border:1px solid rgba(255,255,255,.12);background:rgba(255,255,255,.05);color:inherit;font-size:.85rem;outline:none;"
      />
      <button
        id="${buttonId}"
        style="padding:.45rem 1rem;border-radius:8px;background:#7c6ee0;color:#fff;border:none;cursor:pointer;font-size:.85rem;font-weight:500;"
      >Branch &#x2192;</button>
    </div>
  `;

  body.appendChild(ttCard);
  row.appendChild(avatar);
  row.appendChild(body);
  group.appendChild(row);
  messageStream.appendChild(group);
  scrollToBottom();

  const branchInput = document.getElementById(inputId);
  const branchBtn   = document.getElementById(buttonId);

  const fireBranch = () => {
    const branchPrompt = branchInput ? branchInput.value.trim() : '';
    if (!branchPrompt || !isConnected) return;

    // Switch the active context to the new branch thread and seed it from the checkpoint.
    activeThreadId = branchThreadId;
    sendMessage(branchPrompt, {
      threadId: branchThreadId,
      parentNodeId: node.id,
      branchFrom: { thread_id: meta.threadId, checkpoint_id: meta.checkpointId },
    });
    if (branchInput) branchInput.value = '';
  };

  if (branchBtn)   branchBtn.addEventListener('click', fireBranch);
  if (branchInput) branchInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') fireBranch(); });
};

// ── Init ──────────────────────────────────────────────────────────────────────
updateSendBtn();
