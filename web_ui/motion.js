/* motion.js — Landing page motion: scroll reveals, the hero tree demo,
 * benchmark bars, and the copy button. No dependencies. */

'use strict';

(function () {
  const landing = document.getElementById('landing-page');
  if (!landing) return;

  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  const nav = document.getElementById('nav');
  const progress = document.getElementById('scroll-progress');

  // ── Scroll progress + condensed nav ─────────────────────────────────────────
  let ticking = false;
  const onScroll = () => {
    ticking = false;
    const max = landing.scrollHeight - landing.clientHeight;
    const ratio = max > 0 ? landing.scrollTop / max : 0;
    progress.style.transform = `scaleX(${ratio.toFixed(4)})`;
    nav.classList.toggle('scrolled', landing.scrollTop > 12);
  };
  landing.addEventListener('scroll', () => {
    if (!ticking) { ticking = true; requestAnimationFrame(onScroll); }
  }, { passive: true });
  onScroll();

  // ── In-page links scroll the landing container, not the window ──────────────
  landing.querySelectorAll('a[data-scroll]').forEach((link) => {
    link.addEventListener('click', (event) => {
      const id = link.getAttribute('href').slice(1);
      const target = id === 'top' ? null : document.getElementById(id);
      event.preventDefault();
      const top = target ? target.getBoundingClientRect().top - landing.getBoundingClientRect().top + landing.scrollTop - 72 : 0;
      landing.scrollTo({ top, behavior: reduced.matches ? 'auto' : 'smooth' });
    });
  });

  // ── Reveal on scroll ────────────────────────────────────────────────────────
  const revealables = [...landing.querySelectorAll('[data-reveal]')];
  // Siblings revealed together are staggered by their position in the group.
  revealables.forEach((node) => {
    const siblings = [...node.parentElement.children].filter((child) => child.hasAttribute('data-reveal'));
    node.style.setProperty('--i', String(siblings.indexOf(node)));
  });

  const reveal = (node) => {
    node.classList.add('in');
    if (node.classList.contains('bench')) runBench(node);
    if (node.parentElement && node.parentElement.id === 'pipeline') runPipeline(node.parentElement);
  };

  if ('IntersectionObserver' in window) {
    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        observer.unobserve(entry.target);
        reveal(entry.target);
      });
    }, { root: landing, rootMargin: '0px 0px -10% 0px', threshold: 0.12 });
    revealables.forEach((node) => observer.observe(node));
  } else {
    revealables.forEach(reveal);
  }

  // ── Pipeline: a signal passes through the four nodes once ───────────────────
  let pipelineRan = false;
  function runPipeline(list) {
    if (pipelineRan || reduced.matches) return;
    pipelineRan = true;
    const steps = [...list.children];
    steps.forEach((step, index) => {
      setTimeout(() => step.classList.add('lit'), 500 + index * 420);
      setTimeout(() => step.classList.remove('lit'), 500 + index * 420 + 520);
    });
  }

  // ── Benchmarks: bars fill and numbers count up ──────────────────────────────
  function runBench(container) {
    container.querySelectorAll('.bench-row').forEach((row, index) => {
      const value = parseFloat(row.dataset.bar || '0');
      const fill = row.querySelector('.bench-fill');
      const counter = row.querySelector('[data-count]');
      const end = parseFloat(counter.dataset.count || '0');
      const delay = index * 110;

      fill.style.transitionDelay = `${delay}ms`;
      fill.style.transform = `scaleX(${value / 100})`;

      if (reduced.matches) { counter.textContent = end.toFixed(1); return; }
      const duration = 1100;
      let start = null;
      const tick = (now) => {
        if (start === null) start = now + delay;
        const t = Math.min(1, Math.max(0, (now - start) / duration));
        const eased = 1 - Math.pow(1 - t, 3);
        counter.textContent = (end * eased).toFixed(1);
        if (t < 1) requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    });
  }

  // ── Copy the run commands ───────────────────────────────────────────────────
  const copyBtn = document.getElementById('copy-btn');
  const commands = document.getElementById('run-commands');
  if (copyBtn && commands) {
    let resetTimer = null;
    copyBtn.addEventListener('click', async () => {
      const text = commands.textContent.split('\n').filter((line) => !line.trim().startsWith('#')).join('\n').replace(/\n{2,}/g, '\n').trim();
      const label = copyBtn.querySelector('.copy-label');
      let ok = true;
      try {
        await navigator.clipboard.writeText(text);
      } catch (_) {
        ok = false;
      }
      copyBtn.classList.toggle('copied', ok);
      label.textContent = ok ? 'Copied' : 'Select and copy';
      clearTimeout(resetTimer);
      resetTimer = setTimeout(() => {
        copyBtn.classList.remove('copied');
        label.textContent = 'Copy';
      }, 1800);
    });
  }

  // ── Hero tree demo ──────────────────────────────────────────────────────────
  const heroSvg = document.getElementById('hero-tree-svg');
  if (heroSvg && window.DecisionTreeCanvas) {
    const frame = heroSvg.parentElement;
    const MAX_NODES = 14;
    const forks = [
      'Try a smaller diff',
      'Write the test first',
      'Read the traceback',
      'Search the docs',
      'Run the script',
      'Compare both outputs',
      'Ask for an example',
      'Check the callers',
      'Profile it',
      'Roll back one step',
    ];
    let forkIndex = 0;
    let serial = 0;
    let timers = [];

    const tree = new window.DecisionTreeCanvas(heroSvg, frame, {
      interactive: false,   // the page scrolls here; pan and zoom stay off
      stepX: 158,
      stepY: 92,
      maxLabel: 20,
      onSelect(node) {
        if (tree.size >= MAX_NODES) return;
        serial += 1;
        tree.addNode(`fork-${serial}`, forks[forkIndex % forks.length], node.id);
        forkIndex += 1;
      },
    });

    const seed = () => {
      timers.forEach(clearTimeout);
      timers = [];
      tree.reset();
      forkIndex = 0;
      const steps = [
        ['a', 'Plan the refactor', null],
        ['b', 'Read the module', 'a'],
        ['c', 'List the callers', 'a'],
        ['d', 'Extract a helper', 'b'],
        ['e', 'Inline it instead', 'b'],
      ];
      steps.forEach(([id, label, parent], index) => {
        const add = () => tree.addNode(id, label, parent);
        if (reduced.matches) add();
        else timers.push(setTimeout(add, 500 + index * 380));
      });
    };

    seed();
    document.getElementById('hero-tree-reset').addEventListener('click', seed);
  }
})();
