/* Keep PDF hierarchy and emphasis consistent across both text readers. */
const ReaderTypography = (() => {
  function createBlock(sentence){
    const level = Number.isInteger(sentence.h) && sentence.h >= 1 && sentence.h <= 6 ? sentence.h : 0;
    const block = document.createElement(level ? 'h' + level : 'p');
    block.className = 'doc-block';
    if (level) block.classList.add(sentence.role === 'title' ? 'doc-title' : 'doc-heading', 'level-' + level);
    const roles = {byline:'doc-byline', affiliation:'doc-affiliation', abstract:'doc-abstract', 'abstract-heading':'abstract-heading'};
    if (roles[sentence.role]) block.classList.add(roles[sentence.role]);
    if (['caption','code','table','small'].includes(sentence.k)) block.classList.add('aside', sentence.k);
    const font = sentence.font || {};
    if (Number.isFinite(font.scale)) block.style.setProperty('--source-scale', Math.max(.72, Math.min(2.4, font.scale)));
    if (font.weight) block.style.setProperty('--source-weight', font.weight >= 600 ? 600 : 400);
    if (font.italic) block.style.fontStyle = 'italic';
    if (sentence.align === 'center') block.style.textAlign = 'center';
    return block;
  }

  function fillSentence(element, sentence, highlights = []){
    const text = sentence.t, emphasis = sentence.em || [], breaks = sentence.breaks || [];
    element.textContent = '';
    if (highlights.length) element.dataset.painted = '1';
    else delete element.dataset.painted;
    if (!highlights.length && !emphasis.length && !breaks.length){ element.textContent = text; return; }
    const cuts = [...new Set([0, text.length, ...breaks, ...highlights.flatMap(x => [x.a,x.b]), ...emphasis.flatMap(x => [x[0],x[1]])])]
      .filter(x => Number.isInteger(x) && x >= 0 && x <= text.length).sort((a,b) => a-b);
    for (let k = 0; k < cuts.length - 1; k++){
      const a = cuts[k], b = cuts[k+1];
      let content = document.createTextNode(text.slice(a,b));
      const flags = emphasis.filter(x => x[0] <= a && x[1] >= b).reduce((bits,x) => bits | x[2],0);
      if (flags){
        const style = document.createElement('span');
        if (flags & 1) style.classList.add('pdf-bold');
        if (flags & 2) style.classList.add('pdf-italic');
        style.appendChild(content); content = style;
      }
      const top = highlights.filter(x => x.a <= a && x.b >= b).pop();
      if (top){
        const mark = document.createElement('mark');
        mark.className = 'hl c' + top.h.c + (top.h.note ? ' noted' : '');
        mark.dataset.h = top.h.id;
        mark.appendChild(content); content = mark;
      }
      element.appendChild(content);
      if (breaks.includes(b)) element.appendChild(document.createElement('br'));
    }
  }
  function renderDocument(container, sentences, figures, docId, {showPages = true, onLayout = () => {}} = {}){
    container.replaceChildren();
    const insertions = new Map(), figureNodes = new Map(), groups = new Map(), spans = new Map();
    let page = null, group = null, paragraph = null;
    function pageLabel(number){
      if (page === number) return;
      page = number; group = null;
      if (!showPages) return;
      const label = document.createElement('div'); label.className = 'pg'; label.textContent = 'Page ' + page;
      container.appendChild(label);
    }
    for (const figure of figures || []){
      const before = Math.max(0, Math.min(sentences.length, figure.before));
      if (!insertions.has(before)) insertions.set(before, []);
      insertions.get(before).push(figure);
    }
    function insertFigures(index){
      for (const figure of insertions.get(index) || []){
        pageLabel(figure.page); group = null;
        const box = document.createElement('figure'); box.className = 'doc-figure'; box.dataset.figure = figure.id;
        const link = document.createElement('a'); link.className = 'figure-link';
        link.href = `/api/figure/${encodeURIComponent(docId)}/${figure.id}`; link.target = '_blank'; link.rel = 'noopener';
        link.title = 'Open full-size ' + figure.label;
        link.setAttribute('aria-label', link.title);
        const image = document.createElement('img'); image.loading = 'lazy'; image.decoding = 'async';
        image.alt = figure.label + ' from page ' + figure.page;
        image.width = Math.max(1, Math.round(figure.width * 3)); image.height = Math.max(1, Math.round(figure.height * 3));
        image.style.aspectRatio = `${figure.width} / ${figure.height}`;
        image.src = link.href;
        image.addEventListener('load', onLayout);
        image.addEventListener('error', () => {
          image.hidden = true;
          link.href = `/api/page/${encodeURIComponent(docId)}/${figure.page}`;
          link.textContent = 'Open ' + figure.label + ' on the original PDF page';
          onLayout();
        });
        link.appendChild(image); box.appendChild(link); container.appendChild(box);
        figureNodes.set(figure.id, {box,link});
      }
    }
    sentences.forEach((sentence, index) => {
      insertFigures(index); pageLabel(sentence.p);
      if (sentence.g !== group){
        group = sentence.g; paragraph = createBlock(sentence); container.appendChild(paragraph);
        if (!groups.has(group)) groups.set(group, []);
        groups.get(group).push(paragraph);
      }
      const span = document.createElement('span'); span.className = 's'; span.dataset.i = index;
      fillSentence(span, sentence); paragraph.append(span, ' '); spans.set(index, span);
    });
    insertFigures(sentences.length);
    for (const figure of figures || []){
      const node = figureNodes.get(figure.id); if (!node) continue;
      const captionBlocks = groups.get(figure.caption_group) || [];
      if (captionBlocks.length){
        const caption = document.createElement('figcaption'); caption.className = 'doc-figure-caption';
        caption.id = 'figure-caption-' + figure.id;
        caption.append(...captionBlocks); node.box.setAttribute('aria-describedby', caption.id);
        if (figure.caption_position === 'above') node.box.prepend(caption); else node.box.appendChild(caption);
      }
      const labels = (figure.text_sentences || []).map(index => spans.get(index)).filter(Boolean);
      if (labels.length){
        const details = document.createElement('details'); details.className = 'figure-transcript';
        const summary = document.createElement('summary'); summary.textContent = 'Text in figure';
        const text = document.createElement('div'); text.className = 'figure-text'; details.append(summary, text);
        for (const span of labels){
          const parent = span.parentElement, space = span.nextSibling;
          if (space?.nodeType === Node.TEXT_NODE && !space.textContent.trim()) space.remove();
          text.append(span, ' ');
          if (!parent.querySelector('.s')) parent.remove();
        }
        details.addEventListener('toggle', onLayout); node.box.appendChild(details);
      }
    }
  }

  function reveal(element){
    for (let parent = element?.parentElement; parent; parent = parent.parentElement){
      if (parent.tagName === 'DETAILS') parent.open = true;
    }
  }
  return {createBlock, fillSentence, renderDocument, reveal};
})();
