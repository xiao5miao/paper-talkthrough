/* File actions for both library views. Document IDs and reading state stay stable. */
const LibraryActions = (() => {
  function nameDialog(title, field){
    const dialog = document.createElement('dialog'); dialog.className = 'library-rename-dialog';
    const form = document.createElement('form');
    const heading = document.createElement('h2'); heading.textContent = title;
    const label = document.createElement('label'); label.textContent = field;
    const input = document.createElement('input'); input.type = 'text'; input.required = true;
    input.maxLength = 200; input.autocomplete = 'off'; input.spellcheck = false; label.appendChild(input);
    const error = document.createElement('p'); error.className = 'library-rename-error'; error.setAttribute('role','alert'); error.hidden = true;
    const actions = document.createElement('div'); actions.className = 'library-dialog-actions';
    const cancel = document.createElement('button'); cancel.type = 'button'; cancel.textContent = 'Cancel';
    const save = document.createElement('button'); save.type = 'submit'; save.textContent = 'Save'; save.className = 'library-save';
    actions.append(cancel,save); form.append(heading,label,error,actions); dialog.appendChild(form);
    return {dialog,form,heading,input,error,cancel,save};
  }

  function pdfName(title){
    let name = title.trim().replace(/\.pdf$/i,'').replace(/[<>:"/\\|?*\u0000-\u001f\u007f]/g,'_').replace(/[. ]+$/,'');
    if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(name)) name = '_' + name;
    const encoder = new TextEncoder(); let length = 0, clipped = '';
    for (const char of name){ length += encoder.encode(char).length; if (length > 240) break; clipped += char; }
    return (clipped.replace(/[. ]+$/,'') || 'Untitled') + '.pdf';
  }

  function create(container){
    const entries = new Map();
    let menuState = null, renameState = null, saving = false, fileState = null, fileSaving = false, picking = false;
    const menu = document.createElement('div');
    menu.className = 'library-context-menu'; menu.id = 'library-file-menu';
    menu.setAttribute('role', 'menu'); menu.setAttribute('aria-label', 'Document actions'); menu.hidden = true;
    const rename = document.createElement('button');
    rename.type = 'button'; rename.setAttribute('role', 'menuitem'); rename.textContent = 'Rename…';
    const saveAs = document.createElement('button');
    saveAs.type = 'button'; saveAs.setAttribute('role','menuitem'); saveAs.textContent = 'Save as…';
    menu.append(rename, saveAs);

    const {dialog,form,heading,input,error,cancel,save} = nameDialog('Rename document','Name');
    heading.id = 'library-rename-title'; dialog.setAttribute('aria-labelledby',heading.id); input.name = 'title';
    const fileModal = nameDialog('Save PDF as','File name');
    fileModal.input.maxLength = 244;
    fileModal.dialog.classList.add('library-save-dialog'); fileModal.heading.id = 'library-save-title';
    fileModal.dialog.setAttribute('aria-labelledby',fileModal.heading.id);
    const feedback = document.createElement('p'); feedback.className = 'library-feedback'; feedback.hidden = true;
    feedback.setAttribute('role','status'); container.after(feedback);
    document.body.append(menu, dialog, fileModal.dialog);

    function notify(text, failed = false){
      feedback.textContent = text; feedback.hidden = !text; feedback.classList.toggle('error',failed);
      feedback.setAttribute('role',failed ? 'alert' : 'status');
    }

    async function exportedPDF(entry){
      const response = await fetch('/api/export/' + encodeURIComponent(entry.doc.id), {cache:'no-store'});
      if (!response.ok){
        const result = await response.json().catch(() => ({}));
        throw new Error(typeof result.detail === 'string' ? result.detail : 'Couldn’t prepare this PDF. Try again.');
      }
      if (!response.headers.get('Content-Type')?.includes('application/pdf')) throw new Error('Couldn’t prepare this PDF. Try again.');
      return response;
    }

    function busy(entry, value){
      entry.busy = value; entry.more.disabled = value;
      if (value) entry.more.setAttribute('aria-busy','true'); else entry.more.removeAttribute('aria-busy');
    }

    function openSaveDialog(state){
      fileState = state; fileModal.input.value = pdfName(state.entry.doc.title);
      fileModal.error.hidden = true; fileModal.error.textContent = '';
      fileModal.dialog.showModal(); fileModal.input.focus(); fileModal.input.select();
    }

    async function saveDocument(){
      if (!menuState || picking) return;
      const state = menuState; closeMenu(); notify('');
      if (typeof window.showSaveFilePicker !== 'function'){ openSaveDialog(state); return; }
      let handle;
      picking = true;
      try{
        // Open the native picker during the click, before awaiting the PDF.
        handle = await window.showSaveFilePicker({
          id:'paper-talkthrough-pdf', suggestedName:pdfName(state.entry.doc.title),
          types:[{description:'PDF document',accept:{'application/pdf':['.pdf']}}], excludeAcceptAllOption:true,
        });
      }catch(e){
        if (['SecurityError','NotSupportedError','NotAllowedError'].includes(e.name)) openSaveDialog(state);
        else if (e.name !== 'AbortError') notify('Couldn’t open Save as. Try again.',true);
        if (!fileModal.dialog.open && state.trigger.isConnected) state.trigger.focus({preventScroll:true});
        return;
      }finally { picking = false; }
      const entry = state.entry; busy(entry,true); notify('Saving PDF…');
      try{
        const response = await exportedPDF(entry);
        const writable = await handle.createWritable();
        await response.body.pipeTo(writable);
        notify('Saved ' + handle.name + '.');
      }catch(e){ notify(e.message || 'Couldn’t save this PDF. Try again.',true); }
      finally { busy(entry,false); if (state.trigger.isConnected) state.trigger.focus({preventScroll:true}); }
    }

    fileModal.form.addEventListener('submit',async event => {
      event.preventDefault(); if (fileSaving || !fileState) return;
      if (!fileModal.input.value.trim()){
        fileModal.error.textContent = 'Enter a file name.'; fileModal.error.hidden = false; fileModal.input.focus(); return;
      }
      const entry = fileState.entry, filename = pdfName(fileModal.input.value);
      fileSaving = true; busy(entry,true);
      fileModal.input.disabled = fileModal.cancel.disabled = fileModal.save.disabled = true;
      fileModal.save.textContent = 'Saving…'; fileModal.form.setAttribute('aria-busy','true'); fileModal.error.hidden = true;
      try{
        const blob = await (await exportedPDF(entry)).blob();
        const url = URL.createObjectURL(blob), link = document.createElement('a');
        link.href = url; link.download = filename; document.body.appendChild(link); link.click(); link.remove();
        setTimeout(() => URL.revokeObjectURL(url),30000);
        fileModal.dialog.close(); notify('Download started: ' + filename);
      }catch(e){ fileModal.error.textContent = e.message || 'Couldn’t save this PDF. Try again.'; fileModal.error.hidden = false; }
      finally {
        fileSaving = false; busy(entry,false);
        fileModal.input.disabled = fileModal.cancel.disabled = fileModal.save.disabled = false;
        fileModal.save.textContent = 'Save'; fileModal.form.setAttribute('aria-busy','false');
        if (fileModal.dialog.open) fileModal.input.focus();
      }
    });
    fileModal.cancel.addEventListener('click',() => fileModal.dialog.close());
    fileModal.input.addEventListener('input',() => {fileModal.error.hidden = true;});
    fileModal.dialog.addEventListener('cancel',event => {if (fileSaving) event.preventDefault();});
    fileModal.dialog.addEventListener('close',() => {
      const state = fileState; fileState = null;
      if (state?.trigger.isConnected) state.trigger.focus({preventScroll:true});
    });
    saveAs.addEventListener('click',saveDocument);

    function closeMenu(restoreFocus = false){
      const state = menuState; menuState = null; menu.hidden = true;
      state?.entry.more.setAttribute('aria-expanded', 'false');
      if (restoreFocus && state?.trigger.isConnected) state.trigger.focus({preventScroll:true});
    }

    function openMenu(entry, x, y, trigger){
      if (dialog.open || fileModal.dialog.open || picking || entry.busy) return;
      closeMenu(); menuState = {entry,trigger}; menu.hidden = false;
      entry.more.setAttribute('aria-expanded', 'true');
      const rect = menu.getBoundingClientRect();
      menu.style.left = Math.max(8, Math.min(x, innerWidth - rect.width - 8)) + 'px';
      menu.style.top = Math.max(8, Math.min(y, innerHeight - rect.height - 8)) + 'px';
      rename.focus({preventScroll:true});
    }

    function openRename(){
      if (!menuState) return;
      renameState = menuState; closeMenu();
      input.value = renameState.entry.doc.title;
      error.hidden = true; error.textContent = '';
      dialog.showModal(); input.focus(); input.select();
    }

    function setSaving(value){
      saving = value;
      input.disabled = cancel.disabled = save.disabled = value;
      save.textContent = value ? 'Saving…' : 'Save';
      form.setAttribute('aria-busy', String(value));
    }

    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (saving || !renameState) return;
      const title = input.value.trim(), entry = renameState.entry;
      if (!title){ error.textContent = 'Enter a name.'; error.hidden = false; input.focus(); return; }
      if (title === entry.doc.title){ dialog.close(); return; }
      error.hidden = true; setSaving(true);
      try{
        const response = await fetch('/api/doc/' + encodeURIComponent(entry.doc.id), {
          method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({title}),
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Couldn’t save the new name. Try again.');
        if (typeof result.title !== 'string') throw new Error('Couldn’t save the new name. Try again.');
        entry.doc.title = result.title;
        entry.title.textContent = result.title;
        entry.open.title = result.title;
        entry.more.setAttribute('aria-label', 'Actions for ' + result.title);
        setSaving(false); dialog.close();
      }catch(e){
        setSaving(false);
        error.textContent = e.message === 'Failed to fetch' ? 'Couldn’t reach the server. Try again.' : e.message;
        error.hidden = false; input.focus();
      }
    });
    rename.addEventListener('click', openRename);
    cancel.addEventListener('click', () => dialog.close());
    dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
    dialog.addEventListener('close', () => {
      const state = renameState; renameState = null;
      if (state?.trigger.isConnected) state.trigger.focus({preventScroll:true});
    });
    input.addEventListener('input', () => { error.hidden = true; });
    container.addEventListener('contextmenu', event => {
      const row = event.target.closest('[data-library-id]');
      const entry = row && entries.get(row.dataset.libraryId);
      if (!entry || !container.contains(row)) return;
      event.preventDefault();
      const rect = entry.open.getBoundingClientRect();
      openMenu(entry, event.clientX || rect.left + 16, event.clientY || rect.bottom, entry.open);
    });
    container.addEventListener('keydown', event => {
      if (event.key !== 'ContextMenu' && !(event.shiftKey && event.key === 'F10')) return;
      const row = event.target.closest('[data-library-id]'), entry = row && entries.get(row.dataset.libraryId);
      if (!entry) return;
      event.preventDefault();
      const rect = entry.open.getBoundingClientRect(); openMenu(entry, rect.left + 16, rect.bottom, entry.open);
    });
    menu.addEventListener('keydown', event => {
      if (event.key === 'Escape' || event.key === 'Tab'){ event.preventDefault(); closeMenu(true); }
      else if (['ArrowUp','ArrowDown','Home','End'].includes(event.key)){
        event.preventDefault(); const items = [rename,saveAs], index = items.indexOf(document.activeElement);
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length-1 : (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next].focus();
      }
    });
    document.addEventListener('pointerdown', event => { if (!menu.hidden && !menu.contains(event.target) && !event.target.closest('.library-more')) closeMenu(); });
    document.addEventListener('scroll', () => closeMenu(), true);
    window.addEventListener('resize', () => closeMenu());

    function attach(row, doc, title, open){
      row.dataset.libraryId = doc.id; row.classList.add('library-row'); open.title = doc.title;
      const more = document.createElement('button'); more.type = 'button'; more.className = 'library-more'; more.textContent = '⋯';
      more.title = 'Document actions'; more.setAttribute('aria-label', 'Actions for ' + doc.title);
      more.setAttribute('aria-haspopup', 'menu'); more.setAttribute('aria-expanded', 'false'); more.setAttribute('aria-controls', menu.id);
      const entry = {row,doc,title,open,more}; entries.set(doc.id, entry);
      more.addEventListener('click', () => {
        if (menuState?.entry === entry){ closeMenu(); return; }
        const rect = more.getBoundingClientRect(); openMenu(entry, rect.left, rect.bottom + 4, more);
      });
      row.insertBefore(more, row.querySelector('.del'));
    }

    function reset(){ closeMenu(); if (dialog.open && !saving) dialog.close(); if (fileModal.dialog.open && !fileSaving) fileModal.dialog.close(); notify(''); entries.clear(); }
    return {attach,reset};
  }
  return {create};
})();
