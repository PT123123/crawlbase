(async () => {
  const extract = () => (__EXTRACT__);
  const options = __OPTIONS__;
  const start = performance.now();
  let last = '', stableSince = start, data;
  while (true) {
    data = extract();
    if (data.blocked || data.login) return data;
    const now = performance.now();
    const ids = data.note.comments.map(c => c.id || c.text);
    const signature = JSON.stringify([data.url, data.cards.map(c => c.id), data.note.title,
      data.note.text, ids, data.expanders.map(e => e.text)]);
    if (signature !== last) { last = signature; stableSince = now; }
    const changed = options.before.some(id => !ids.includes(id)) || ids.some(id => !options.before.includes(id));
    const pageReady = location.pathname === options.path &&
      (options.search ? data.cards.length > 0 :
        !!(document.querySelector('.note-container, .note-detail-mask') && (data.note.title || data.note.text)));
    const ready = options.mode === 'comments' ? changed : options.mode === 'cards' ?
      data.cards.some(c => !options.before.includes(c.id)) : pageReady;
    if (ready && now - start >= 1200 && now - stableSince >= 600) break;
    if (now - start >= options.timeout_ms) break;
    await new Promise(resolve => setTimeout(resolve, 300));
  }
  data.wait_ms = Math.round(performance.now() - start);
  return data;
})()
