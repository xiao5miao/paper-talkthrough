/* PDF-only zoom; page images and percentage-based overlays share one size. */
window.PDFPageZoom = (() => {
  const MIN = .5, MAX = 4;
  const clamp = value => Math.max(MIN, Math.min(MAX, value));

  function create({reader, pages, notes, controls, initialZoom = 1, onChange, onInteract, onLayout}){
    const parsed = Number(initialZoom);
    let zoom = Number.isFinite(parsed) && parsed > 0 ? clamp(parsed) : 1;
    let active = false, fitWidth = 0, maxWidth = Infinity, resizeFrame = 0, gestureStartZoom = null;
    const out = controls.querySelector('#zoomOut'), reset = controls.querySelector('#zoomReset'), into = controls.querySelector('#zoomIn');

    function updateControls(){
      const percent = Math.round(zoom * 100);
      reset.textContent = percent + '%';
      reset.setAttribute('aria-label', `Zoom ${percent}%. Fit to width`);
      out.disabled = zoom <= MIN;
      into.disabled = zoom >= MAX;
    }

    function fittedWidth(){
      const style = getComputedStyle(reader);
      let width = reader.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
      if (getComputedStyle(notes).display !== 'none'){
        width -= notes.getBoundingClientRect().width + parseFloat(getComputedStyle(pages.parentElement).columnGap);
      }
      return Math.max(1, Math.min(maxWidth, width));
    }

    // Anchor to a particular page so the fixed gaps between pages never drift.
    function captureAnchor(clientX, clientY){
      const viewport = reader.getBoundingClientRect();
      const x = Number.isFinite(clientX) && clientX >= viewport.left && clientX <= viewport.right ? clientX : viewport.left + reader.clientWidth / 2;
      const y = Number.isFinite(clientY) && clientY >= viewport.top && clientY <= viewport.bottom ? clientY : viewport.top + reader.clientHeight / 2;
      const hit = document.elementFromPoint(x, y)?.closest('.pgwrap');
      const page = (hit && pages.contains(hit) ? hit : null) ||
        [...pages.children].find(element => element.getBoundingClientRect().bottom >= y) || pages.lastElementChild;
      if (!page) return null;
      const rect = page.getBoundingClientRect();
      const px = Math.max(rect.left, Math.min(rect.right, x)), py = Math.max(rect.top, Math.min(rect.bottom, y));
      return {page, x:(px - rect.left) / rect.width, y:(py - rect.top) / rect.height, clientX:px, clientY:py};
    }

    function applySize(anchor){
      pages.style.width = fitWidth * zoom + 'px';
      if (anchor){
        const rect = anchor.page.getBoundingClientRect();
        reader.scrollLeft += rect.left + anchor.x * rect.width - anchor.clientX;
        reader.scrollTop += rect.top + anchor.y * rect.height - anchor.clientY;
      }
      updateControls();
      onLayout?.();
    }

    function zoomTo(value, x, y){
      if (!active || !Number.isFinite(value)) return;
      const next = clamp(value);
      if (Math.abs(next - zoom) < .00001) return;
      const anchor = captureAnchor(x, y);
      onInteract?.();
      zoom = next;
      applySize(anchor);
      onChange?.(zoom);
    }

    function refresh(){
      cancelAnimationFrame(resizeFrame);
      resizeFrame = requestAnimationFrame(() => {
        if (!active) return;
        const width = fittedWidth();
        if (Math.abs(width - fitWidth) < .5) return;
        const anchor = captureAnchor();
        fitWidth = width;
        applySize(anchor);
      });
    }

    function setActive(value){
      if (value === active) return;
      if (value) maxWidth = parseFloat(getComputedStyle(pages).flexBasis) || Infinity;
      active = value;
      gestureStartZoom = null;
      reader.classList.toggle('page-view', active);
      controls.classList.toggle('hidden', !active);
      if (active){ fitWidth = fittedWidth(); applySize(null); }
      else pages.style.removeProperty('width');
    }

    out.addEventListener('click', () => zoomTo(zoom / 1.2));
    into.addEventListener('click', () => zoomTo(zoom * 1.2));
    reset.addEventListener('click', () => zoomTo(1));

    // Chromium/Firefox expose trackpad pinches as ctrl+wheel events. Ordinary
    // wheel and two-finger scrolling remain available to navigate the PDF.
    reader.addEventListener('wheel', event => {
      if (!active || !(event.ctrlKey || event.metaKey)) return;
      event.preventDefault();
      if (gestureStartZoom !== null) return;
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? reader.clientHeight : 1;
      const delta = Math.max(-100, Math.min(100, event.deltaY * unit));
      zoomTo(zoom * Math.exp(-delta * .003), event.clientX, event.clientY);
    }, {passive:false});

    // Safari reports native trackpad pinches through gesture events instead.
    reader.addEventListener('gesturestart', event => {
      if (!active) return;
      event.preventDefault(); gestureStartZoom = zoom;
    }, {passive:false});
    reader.addEventListener('gesturechange', event => {
      if (!active || gestureStartZoom === null) return;
      event.preventDefault();
      zoomTo(gestureStartZoom * event.scale, event.clientX, event.clientY);
    }, {passive:false});
    reader.addEventListener('gestureend', event => {
      if (!active) return;
      event.preventDefault(); gestureStartZoom = null;
    }, {passive:false});

    new ResizeObserver(refresh).observe(reader);
    addEventListener('resize', refresh);
    updateControls();
    return {setActive};
  }

  return {create};
})();
