/* Heading navigation shared by the desktop and phone readers. */
const ReaderContents = (() => {
  function create({root, content, panel, toggle, getPosition, topOffset = () => 72, onNavigate = () => {}, observe = []}){
    const list = panel.querySelector('.toc-list');
    let entries = [], landmarks = [], active = -1, frame = 0, measure = false, destroyed = false;
    const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');

    function close(returnFocus = false){
      panel.classList.remove('is-open');
      toggle.setAttribute('aria-expanded', 'false');
      if (returnFocus) toggle.focus();
    }

    function setActive(index){
      if (index === active || index < 0 || !entries[index]) return;
      entries[active]?.link.removeAttribute('aria-current');
      active = index;
      const link = entries[index].link;
      link.setAttribute('aria-current', 'location');
      // Only scroll the contents list; never move the article to reveal a link.
      const bounds = list.getBoundingClientRect(), rect = link.getBoundingClientRect();
      if (rect.top < bounds.top) list.scrollTop += rect.top - bounds.top - 8;
      else if (rect.bottom > bounds.bottom) list.scrollTop += rect.bottom - bounds.bottom + 8;
    }

    function update(){
      if (!entries.length || root.getClientRects().length === 0) return;
      const line = root.scrollTop + topOffset();
      let lo = 0, hi = landmarks.length;
      while (lo < hi){
        const mid = (lo + hi) >> 1;
        if (landmarks[mid].top <= line) lo = mid + 1; else hi = mid;
      }
      const atBottom = root.scrollHeight > root.clientHeight + 2 && root.scrollTop + root.clientHeight >= root.scrollHeight - 2;
      setActive(landmarks[atBottom ? landmarks.length - 1 : Math.max(0, lo - 1)].index);
    }

    function position(entry){
      const custom = getPosition?.(entry);
      return Number.isFinite(custom) ? custom : entry.heading.getBoundingClientRect().top - root.getBoundingClientRect().top + root.scrollTop;
    }

    function schedule(remeasure = false){
      if (destroyed) return;
      measure ||= remeasure;
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        if (measure){
          landmarks = entries.map((entry,index) => ({index,top:position(entry)})).sort((a,b) => a.top - b.top);
          panel.style.setProperty('--contents-top', root.getBoundingClientRect().top + 8 + 'px');
          panel.style.setProperty('--contents-height', Math.max(0,root.clientHeight - 16) + 'px');
          measure = false;
        }
        update();
      });
    }

    function navigate(event){
      const link = event.target.closest('.toc-link');
      if (!link || !panel.contains(link)) return;
      event.preventDefault();
      const entry = entries[Number(link.dataset.section)];
      if (!entry) return;
      onNavigate(entry);
      close();
      root.scrollTo({top:Math.max(0, position(entry) - topOffset() + 1), behavior:reducedMotion.matches ? 'auto' : 'smooth'});
      if (event.detail === 0 && entry.heading.getClientRects().length){
        entry.heading.tabIndex = -1;
        entry.heading.focus({preventScroll:true});
      }
      schedule(true);
    }

    function build(){
      list.replaceChildren();
      active = -1;
      const headings = [...content.querySelectorAll('h1.doc-block,h2.doc-block,h3.doc-block,h4.doc-block,h5.doc-block,h6.doc-block')];
      entries = headings.map((heading, index) => {
        const sentence = Number(heading.querySelector('.s')?.dataset.i);
        heading.id = 'document-heading-' + index;
        const item = document.createElement('li'), link = document.createElement('a');
        const label = heading.textContent.trim().replace(/\s+/g, ' ');
        link.className = 'toc-link';
        link.href = '#' + heading.id;
        link.textContent = index === 0 && heading.classList.contains('doc-title') ? 'Overview' : label;
        link.title = label;
        link.dataset.section = index;
        link.style.setProperty('--depth', Math.max(0, Number(heading.tagName.slice(1)) - 2));
        item.appendChild(link); list.appendChild(item);
        return {heading, sentence, link};
      });
      // A title by itself does not need a navigation column.
      const empty = !entries.length || (entries.length === 1 && headings[0].classList.contains('doc-title'));
      panel.hidden = toggle.hidden = empty;
      if (empty){ entries = []; list.replaceChildren(); }
      close();
      schedule(true);
    }

    const scroll = () => schedule();
    const refresh = () => schedule(true);
    const toggleMenu = () => {
      const open = panel.classList.toggle('is-open');
      toggle.setAttribute('aria-expanded', String(open));
      if (open) schedule(true);
    };
    const closeButton = panel.querySelector('.toc-close');
    const dismiss = event => {
      if (!panel.classList.contains('is-open')) return;
      if (event.type === 'keydown'){
        if (event.key === 'Escape'){ close(true); event.preventDefault(); }
      } else if (!panel.contains(event.target) && !toggle.contains(event.target)) close();
    };
    const closeMenu = () => close(true);
    const observer = new ResizeObserver(refresh);
    [root, content, ...observe].forEach(element => observer.observe(element));
    root.addEventListener('scroll', scroll, {passive:true});
    panel.addEventListener('click', navigate);
    toggle.addEventListener('click', toggleMenu);
    closeButton?.addEventListener('click', closeMenu);
    document.addEventListener('pointerdown', dismiss);
    document.addEventListener('keydown', dismiss);
    window.addEventListener('resize', refresh);
    document.fonts?.ready.then(refresh);
    document.fonts?.addEventListener('loadingdone', refresh);
    build();

    function destroy(){
      destroyed = true;
      cancelAnimationFrame(frame);
      observer.disconnect();
      root.removeEventListener('scroll', scroll);
      panel.removeEventListener('click', navigate);
      toggle.removeEventListener('click', toggleMenu);
      closeButton?.removeEventListener('click', closeMenu);
      document.removeEventListener('pointerdown', dismiss);
      document.removeEventListener('keydown', dismiss);
      window.removeEventListener('resize', refresh);
      document.fonts?.removeEventListener('loadingdone', refresh);
      close(); list.replaceChildren(); panel.hidden = toggle.hidden = true;
    }
    return {refresh, destroy};
  }
  return {create};
})();
