/* tree.js — Decision tree canvas: SVG pan/zoom nodes with Bezier paths */

'use strict';

class DecisionTreeCanvas {
  constructor(svgId, containerId) {
    this.svg       = document.getElementById(svgId);
    this.root      = document.getElementById('tree-svg-root');
    this.container = document.getElementById(containerId);

    this.nodes     = [];   // { id, label, parentId, x, y }
    this.activeId  = null;

    // Node sizing used by the layout pass
    this.NODE_STEP_X = 130;
    this.NODE_STEP_Y = 90;

    // Pan state
    this.panX = 40;
    this.panY = 40;

    this._bindPan();
    this._updateTransform();
  }

  // ── Public API ────────────────────────────────────────────────────────────

  addNode(id, label, parentId = null) {
    // Ignore duplicate ids (e.g. a re-render race).
    if (this.nodes.some(n => n.id === id)) return;
    if (parentId && !this.nodes.some(n => n.id === parentId)) parentId = null;

    this.nodes.push({ id, label, parentId, x: 0, y: 0 });
    this.activeId = id;
    this._render();
  }

  reset() {
    this.nodes    = [];
    this.activeId = null;
    if (this.root) this.root.innerHTML = '';
    this.panX = 40;
    this.panY = 40;
    this._updateTransform();
  }

  // ── Layout ────────────────────────────────────────────────────────────────

  _layout() {
    const byId = new Map(this.nodes.map(n => [n.id, n]));
    const children = new Map();
    const roots = [];

    for (const node of this.nodes) {
      if (node.parentId && byId.has(node.parentId)) {
        if (!children.has(node.parentId)) children.set(node.parentId, []);
        children.get(node.parentId).push(node);
      } else {
        node.parentId = null;
        roots.push(node);
      }
    }

    const placed = new Set();
    const place = (node, x, y) => {
      if (!node || placed.has(node.id)) return;
      placed.add(node.id);
      node.x = x;
      node.y = y;

      const kids = children.get(node.id) || [];
      const totalWidth = (kids.length - 1) * this.NODE_STEP_X;
      kids.forEach((kid, i) => {
        place(kid, x - totalWidth / 2 + i * this.NODE_STEP_X, y + this.NODE_STEP_Y);
      });
    };

    let rootY = 30;
    roots.forEach(root => {
      place(root, 110, rootY);
      rootY += this.NODE_STEP_Y + 20;
    });

    // Any disconnected cycle nodes still get a position.
    this.nodes.forEach((node, i) => {
      if (!placed.has(node.id)) place(node, 110, rootY + i * this.NODE_STEP_Y);
    });
  }

  // ── Rendering ────────────────────────────────────────────────────────────

  _render() {
    if (!this.root) return;
    this._layout();
    this.root.innerHTML = '';

    // 1. Draw bezier paths first (behind nodes)
    this.nodes.forEach(node => {
      if (!node.parentId) return;
      const parent = this.nodes.find(n => n.id === node.parentId);
      if (!parent) return;

      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      const midY = (parent.y + node.y) / 2;
      path.setAttribute('d', `M${parent.x},${parent.y} C${parent.x},${midY} ${node.x},${midY} ${node.x},${node.y}`);
      path.setAttribute('class', node.id === this.activeId ? 'c-path active' : 'c-path');
      this.root.appendChild(path);
    });

    // 2. Draw nodes
    this.nodes.forEach(node => {
      const isActive = node.id === this.activeId;
      const g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
      g.setAttribute('transform', `translate(${node.x},${node.y})`);

      const circle = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
      circle.setAttribute('r', '8');
      circle.setAttribute('class', isActive ? 'c-node-dot active' : 'c-node-dot');

      const text = document.createElementNS('http://www.w3.org/2000/svg', 'text');
      text.setAttribute('x', '14');
      text.setAttribute('y', '4');
      text.setAttribute('class', isActive ? 'c-node-text active' : 'c-node-text');
      const maxLen = 18;
      text.textContent = node.label.length > maxLen
        ? node.label.slice(0, maxLen) + '…'
        : node.label;

      g.appendChild(circle);
      g.appendChild(text);

      // Click → time travel
      g.style.cursor = 'pointer';
      g.addEventListener('click', (e) => {
        e.stopPropagation();
        this.activeId = node.id;
        this._render();
        if (typeof window.onNodeSelect === 'function') {
          window.onNodeSelect(node);
        }
      });

      this.root.appendChild(g);
    });

    this._updateTransform();
  }

  // ── Pan & Zoom ────────────────────────────────────────────────────────────

  _bindPan() {
    if (!this.container) return;

    let dragging = false;
    let startX = 0, startY = 0;

    this.container.addEventListener('mousedown', (e) => {
      if (e.target.tagName === 'circle' || e.target.tagName === 'text') return;
      dragging = true;
      startX = e.clientX - this.panX;
      startY = e.clientY - this.panY;
      this.container.style.cursor = 'grabbing';
    });

    window.addEventListener('mousemove', (e) => {
      if (!dragging) return;
      this.panX = e.clientX - startX;
      this.panY = e.clientY - startY;
      this._updateTransform();
    });

    window.addEventListener('mouseup', () => {
      if (dragging) {
        dragging = false;
        if (this.container) this.container.style.cursor = '';
      }
    });
  }

  _updateTransform() {
    if (this.root) {
      this.root.setAttribute('transform', `translate(${this.panX},${this.panY})`);
    }
  }
}

// ── Init ───────────────────────────────────────────────────────────────────
window.treeCanvas = new DecisionTreeCanvas('tree-canvas-svg', 'tree-viewport-container');
