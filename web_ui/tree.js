/* tree.js — Decision tree canvas.
 *
 * An SVG tree that animates between layouts: new nodes grow out of their
 * parent, siblings slide aside, and the path back to the root lights up.
 * Supports drag-to-pan, wheel / pinch zoom anchored at the cursor, and
 * keyboard selection. Used by the chat canvas and the landing-page demo.
 */

'use strict';

const SVG_NS = 'http://www.w3.org/2000/svg';
const MIN_ZOOM = 0.35;
const MAX_ZOOM = 2.5;
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

class DecisionTreeCanvas {
  /**
   * @param {string|SVGSVGElement} svg        The <svg> element or its id.
   * @param {string|HTMLElement}  container   The element that receives pan / zoom input.
   * @param {object} [options]
   * @param {boolean} [options.interactive=true]  Enable pan and zoom.
   * @param {function} [options.onSelect]         Called with the node when it is selected.
   * @param {number} [options.stepX=150]
   * @param {number} [options.stepY=84]
   * @param {number} [options.maxLabel=18]
   */
  constructor(svg, container, options = {}) {
    this.svg = typeof svg === 'string' ? document.getElementById(svg) : svg;
    this.container = typeof container === 'string' ? document.getElementById(container) : container;
    this.root = this.svg ? this.svg.querySelector('.tree-root, #tree-svg-root') : null;

    this.interactive = options.interactive !== false;
    this.onSelect = options.onSelect || null;
    this.stepX = options.stepX || 150;
    this.stepY = options.stepY || 84;
    this.maxLabel = options.maxLabel || 18;

    this.nodes = new Map();       // id -> node record
    this.activeId = null;
    this.hoverId = null;

    this.view = { x: 40, y: 40, k: 1 };     // what is drawn
    this.target = { x: 40, y: 40, k: 1 };   // where the view is heading
    this.userMoved = false;                 // stops auto-fit once the user pans or zooms
    this.frame = null;
    this.lastTime = 0;
    this.reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

    if (!this.svg || !this.root) return;

    if (this.interactive && this.container) this._bindViewport();
    if (this.container && 'ResizeObserver' in window) {
      new ResizeObserver(() => { if (!this.userMoved) this.fit(false); }).observe(this.container);
    }
    this._draw();
  }

  // ── Public API ────────────────────────────────────────────────────────────

  get size() { return this.nodes.size; }

  addNode(id, label, parentId = null) {
    if (!this.root || this.nodes.has(id)) return;
    const parent = parentId ? this.nodes.get(parentId) : null;

    const node = {
      id,
      label: String(label || ''),
      parentId: parent ? parent.id : null,
      // Start where the parent is so the node visibly grows out of it.
      x: parent ? parent.x : 0,
      y: parent ? parent.y : 0,
      tx: 0,
      ty: 0,
      scale: 0,
    };
    this._createElements(node);
    this.nodes.set(id, node);
    this.activeId = id;

    this._layout();
    this._updateClasses();
    if (!this.userMoved) this.fit(true);
    this._schedule();
  }

  setActive(id) {
    if (!this.nodes.has(id)) return;
    this.activeId = id;
    this._updateClasses();
  }

  reset() {
    this.nodes.clear();
    this.activeId = null;
    this.hoverId = null;
    this.userMoved = false;
    if (this.root) this.root.replaceChildren();
    this.view = { x: 40, y: 40, k: 1 };
    this.target = { x: 40, y: 40, k: 1 };
    this._draw();
  }

  /** Centre the whole tree in the container. */
  fit(animate = true) {
    if (!this.container || this.nodes.size === 0) return;
    const rect = this.container.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;

    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    const labelWidth = this.maxLabel * 6.8 + 22;
    this.nodes.forEach((n) => {
      minX = Math.min(minX, n.tx - 14);
      maxX = Math.max(maxX, n.tx + labelWidth);
      minY = Math.min(minY, n.ty - 16);
      maxY = Math.max(maxY, n.ty + 16);
    });

    const pad = 28;
    const width = Math.max(1, maxX - minX);
    const height = Math.max(1, maxY - minY);
    const k = clamp(Math.min((rect.width - pad * 2) / width, (rect.height - pad * 2) / height, 1), MIN_ZOOM, 1);

    this.target = {
      k,
      x: (rect.width - width * k) / 2 - minX * k,
      y: (rect.height - height * k) / 2 - minY * k,
    };
    this.userMoved = false;
    if (!animate || this.reducedMotion.matches) this.view = { ...this.target };
    this._schedule();
  }

  /** Zoom by a factor around the centre of the container (for + / − buttons). */
  zoomBy(factor) {
    if (!this.container) return;
    const rect = this.container.getBoundingClientRect();
    this._zoomAt(rect.width / 2, rect.height / 2, this.target.k * factor);
  }

  // ── Layout ────────────────────────────────────────────────────────────────

  _layout() {
    const children = new Map();
    const roots = [];
    this.nodes.forEach((node) => {
      if (node.parentId && this.nodes.has(node.parentId)) {
        if (!children.has(node.parentId)) children.set(node.parentId, []);
        children.get(node.parentId).push(node);
      } else {
        roots.push(node);
      }
    });

    // Leaves take consecutive columns; a parent sits centred above its children.
    let column = 0;
    const place = (node, depth) => {
      const kids = children.get(node.id) || [];
      node.ty = depth * this.stepY;
      if (kids.length === 0) {
        node.tx = column * this.stepX;
        column += 1;
        return;
      }
      kids.forEach((kid) => place(kid, depth + 1));
      node.tx = (kids[0].tx + kids[kids.length - 1].tx) / 2;
    };
    roots.forEach((rootNode) => place(rootNode, 0));
  }

  // ── Elements ──────────────────────────────────────────────────────────────

  _createElements(node) {
    const path = document.createElementNS(SVG_NS, 'path');
    path.setAttribute('class', 'c-path');
    if (!node.parentId) path.setAttribute('visibility', 'hidden');

    const g = document.createElementNS(SVG_NS, 'g');
    g.setAttribute('class', 'c-node');
    g.setAttribute('tabindex', '0');
    g.setAttribute('role', 'button');
    g.setAttribute('aria-label', `Branch from: ${node.label}`);

    const inner = document.createElementNS(SVG_NS, 'g');
    inner.setAttribute('class', 'c-node-inner');

    const hit = document.createElementNS(SVG_NS, 'circle');
    hit.setAttribute('r', '18');
    hit.setAttribute('class', 'c-hit');

    const ring = document.createElementNS(SVG_NS, 'circle');
    ring.setAttribute('r', '6');
    ring.setAttribute('class', 'c-ring');

    const dot = document.createElementNS(SVG_NS, 'circle');
    dot.setAttribute('r', '6');
    dot.setAttribute('class', 'c-dot');

    const text = document.createElementNS(SVG_NS, 'text');
    text.setAttribute('x', '16');
    text.setAttribute('y', '4');
    text.setAttribute('class', 'c-label');
    text.textContent = node.label.length > this.maxLabel
      ? `${node.label.slice(0, this.maxLabel).trimEnd()}…`
      : node.label;

    const title = document.createElementNS(SVG_NS, 'title');
    title.textContent = node.label;

    inner.append(hit, ring, dot, text);
    g.append(title, inner);

    const select = () => {
      this.activeId = node.id;
      this._updateClasses();
      if (this.onSelect) this.onSelect(node);
      else if (typeof window.onNodeSelect === 'function' && this === window.treeCanvas) window.onNodeSelect(node);
    };
    g.addEventListener('click', (event) => {
      if (this._dragged) return;
      event.stopPropagation();
      select();
    });
    g.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        select();
      }
    });
    const setHover = (id) => { this.hoverId = id; this._updateClasses(); };
    g.addEventListener('pointerenter', () => setHover(node.id));
    g.addEventListener('pointerleave', () => setHover(null));
    g.addEventListener('focus', () => setHover(node.id));
    g.addEventListener('blur', () => setHover(null));

    // Paths sit behind every node.
    this.root.insertBefore(path, this.root.firstChild);
    this.root.appendChild(g);
    node.el = { g, inner, path };
  }

  _ancestry(id) {
    const ids = new Set();
    let current = id ? this.nodes.get(id) : null;
    while (current) {
      ids.add(current.id);
      current = current.parentId ? this.nodes.get(current.parentId) : null;
    }
    return ids;
  }

  _updateClasses() {
    const activePath = this._ancestry(this.activeId);
    const hoverPath = this._ancestry(this.hoverId);
    this.nodes.forEach((node) => {
      const onPath = activePath.has(node.id);
      const onHover = hoverPath.has(node.id);
      node.el.g.classList.toggle('active', node.id === this.activeId);
      node.el.g.classList.toggle('on-path', onPath);
      node.el.g.classList.toggle('on-hover', onHover);
      node.el.path.classList.toggle('on-path', onPath);
      node.el.path.classList.toggle('on-hover', onHover);
    });
  }

  // ── Animation loop ────────────────────────────────────────────────────────

  _schedule() {
    if (this.frame !== null) return;
    this.lastTime = performance.now();
    this.frame = requestAnimationFrame((now) => this._tick(now));
  }

  _tick(now) {
    this.frame = null;
    const dt = Math.min(64, now - this.lastTime);
    this.lastTime = now;
    // Exponential ease: frame-rate independent, settles in roughly 400ms.
    const ease = this.reducedMotion.matches ? 1 : 1 - Math.exp(-dt / 95);
    let moving = false;

    const step = (from, to, epsilon) => {
      const delta = to - from;
      if (Math.abs(delta) < epsilon) return to;
      moving = true;
      return from + delta * ease;
    };

    this.nodes.forEach((node) => {
      node.x = step(node.x, node.tx, 0.05);
      node.y = step(node.y, node.ty, 0.05);
      node.scale = step(node.scale, 1, 0.002);
    });
    this.view.x = step(this.view.x, this.target.x, 0.05);
    this.view.y = step(this.view.y, this.target.y, 0.05);
    this.view.k = step(this.view.k, this.target.k, 0.0005);

    this._draw();
    if (moving) this.frame = requestAnimationFrame((time) => this._tick(time));
  }

  _draw() {
    if (!this.root) return;
    const { x, y, k } = this.view;
    this.root.setAttribute('transform', `translate(${x.toFixed(2)},${y.toFixed(2)}) scale(${k.toFixed(4)})`);

    this.nodes.forEach((node) => {
      node.el.g.setAttribute('transform', `translate(${node.x.toFixed(2)},${node.y.toFixed(2)})`);
      node.el.inner.setAttribute('transform', `scale(${node.scale.toFixed(3)})`);

      const parent = node.parentId ? this.nodes.get(node.parentId) : null;
      if (!parent) return;
      const midY = (parent.y + node.y) / 2;
      node.el.path.setAttribute(
        'd',
        `M${parent.x.toFixed(2)},${parent.y.toFixed(2)} C${parent.x.toFixed(2)},${midY.toFixed(2)} ${node.x.toFixed(2)},${midY.toFixed(2)} ${node.x.toFixed(2)},${node.y.toFixed(2)}`
      );
    });
  }

  // ── Pan & zoom ────────────────────────────────────────────────────────────

  _zoomAt(px, py, nextZoom) {
    const next = clamp(nextZoom, MIN_ZOOM, MAX_ZOOM);
    const ratio = next / this.target.k;
    // Keep the point under the cursor stationary while the scale changes.
    this.target = {
      k: next,
      x: px - (px - this.target.x) * ratio,
      y: py - (py - this.target.y) * ratio,
    };
    this.userMoved = true;
    this._schedule();
  }

  _bindViewport() {
    const el = this.container;
    const pointers = new Map();
    let panStart = null;
    let pinchStart = null;
    this._dragged = false;

    const localPoint = (event) => {
      const rect = el.getBoundingClientRect();
      return { x: event.clientX - rect.left, y: event.clientY - rect.top };
    };

    el.addEventListener('pointerdown', (event) => {
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      pointers.set(event.pointerId, localPoint(event));
      this._dragged = false;

      if (pointers.size === 1) {
        panStart = { px: event.clientX, py: event.clientY, x: this.target.x, y: this.target.y };
      } else if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        pinchStart = { distance: Math.hypot(a.x - b.x, a.y - b.y), k: this.target.k };
        panStart = null;
      }
    });

    el.addEventListener('pointermove', (event) => {
      if (!pointers.has(event.pointerId)) return;
      pointers.set(event.pointerId, localPoint(event));

      if (pointers.size === 2 && pinchStart) {
        const [a, b] = [...pointers.values()];
        const distance = Math.hypot(a.x - b.x, a.y - b.y);
        if (pinchStart.distance > 0) {
          this._dragged = true;
          this._zoomAt((a.x + b.x) / 2, (a.y + b.y) / 2, pinchStart.k * (distance / pinchStart.distance));
          this.view = { ...this.target };
        }
        return;
      }

      if (!panStart) return;
      const dx = event.clientX - panStart.px;
      const dy = event.clientY - panStart.py;
      if (!this._dragged && Math.hypot(dx, dy) < 4) return;

      if (!this._dragged) {
        this._dragged = true;
        el.classList.add('is-panning');
        // Capture only once a drag has really started, so node clicks still land.
        try { el.setPointerCapture(event.pointerId); } catch (_) { /* pointer already gone */ }
      }
      this.userMoved = true;
      this.target.x = panStart.x + dx;
      this.target.y = panStart.y + dy;
      // Panning tracks the pointer 1:1, with no easing lag.
      this.view.x = this.target.x;
      this.view.y = this.target.y;
      this._schedule();
    });

    const release = (event) => {
      pointers.delete(event.pointerId);
      if (pointers.size < 2) pinchStart = null;
      if (pointers.size === 0) {
        panStart = null;
        el.classList.remove('is-panning');
        // Let the click that follows this pointerup see the flag, then clear it.
        setTimeout(() => { this._dragged = false; }, 0);
      }
    };
    el.addEventListener('pointerup', release);
    el.addEventListener('pointercancel', release);

    el.addEventListener('wheel', (event) => {
      event.preventDefault();
      // Normalise line / page deltas (Firefox) and scale by magnitude so a
      // trackpad flick doesn't slam the view to its limit.
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 100 : 1);
      const point = localPoint(event);
      this._zoomAt(point.x, point.y, this.target.k * Math.exp(-delta * 0.0018));
    }, { passive: false });
  }
}

window.DecisionTreeCanvas = DecisionTreeCanvas;

// The chat canvas. main.js listens for selections through window.onNodeSelect.
window.treeCanvas = new DecisionTreeCanvas('tree-canvas-svg', 'tree-viewport-container');
