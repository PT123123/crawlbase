(() => {
  const text = (root, selector) => (root.querySelector(selector)?.innerText || '').trim();
  const visible = e => !!(e && e.getClientRects().length);
  const body = document.body?.innerText || '';
  const challenge = [...document.querySelectorAll('[class*="captcha"], [class*="verify"], [class*="risk"]')]
    .some(e => visible(e) && /验证|频繁|异常|安全/.test(e.innerText));
  const blocked = challenge || /安全验证|访问受限|访问过于频繁|账号异常/.test(document.title)
    || (body.length < 2000 && /访问过于频繁|网络安全验证|请求被拒绝|IP.*风险/.test(body));
  const login = [...document.querySelectorAll('.login-container, .login-modal, .login-mask')].some(visible);
  const cards = [...document.querySelectorAll('section.note-item')].map(e => {
    const a = e.querySelector('a.cover[href], a.title[href]');
    return {id: e.dataset.noteId || a?.pathname.split('/').pop(), url: a?.href,
      media_type: e.querySelector('.play-icon, .video-icon, video, use[href*="#play"], use[xlink\\:href*="#play"]') ? 'video' : (e.querySelector('a.cover img') ? 'image' : 'unknown'),
      title: text(e, '.title'), author: text(e, '.author .name'), likes: text(e, '.like-wrapper .count')};
  }).filter(e => e.id && e.url);
  const root = document.querySelector('.note-detail-mask, .note-container') || document;
  // 只投影当前笔记评论的关系字段；不导出 state、用户 token 或 cookie。
  const relations = new Map();
  const currentId = location.pathname.split('/').pop();
  const entry = window.__INITIAL_STATE__?.note?.noteDetailMap?.[currentId];
  const pending = [...(entry?.comments?.list || [])].reverse().map(comment => ({comment, rootId: null}));
  while (pending.length) {
    const {comment: c, rootId} = pending.pop();
    const id = c.id ? 'comment-' + String(c.id).replace(/^comment-/, '') : null;
    if (!id || relations.has(id)) continue;
    const target = c.targetComment || c.target_comment;
    relations.set(id, {root_id: rootId || id, parent_id: target?.id ? 'comment-' + String(target.id).replace(/^comment-/, '') : null,
      reply_to_author: target?.userInfo?.nickname || target?.user_info?.nickname || null,
      reply_to_user_id: target?.userInfo?.userId || target?.user_info?.user_id || null,
      relation_source: target?.id ? 'page_state_target' : (rootId ? 'unresolved' : 'top_level')});
    const subs = c.subComments || c.sub_comments || [];
    for (let i = subs.length - 1; i >= 0; i--) pending.push({comment: subs[i], rootId: rootId || id});
  }
  const comments = [...root.querySelectorAll('.comment-item')].map((e, dom_order) => {
    const id = e.id || e.getAttribute('data-id') || '';
    const reply = e.classList.contains('comment-item-sub') || !!e.closest('.reply-container, .sub-comments');
    const thread = e.closest('.parent-comment')?.querySelector('.comment-item');
    const relation = relations.get(id) || {root_id: reply ? (thread?.id || null) : id,
      parent_id: null, reply_to_author: null, reply_to_user_id: null,
      relation_source: reply ? 'unresolved' : 'top_level'};
    return {
    id, ...relation,
    dom_order, dom_root_id: thread?.id || (reply ? null : id),
    dom_depth: (() => {let depth=0;for(let p=e.parentElement;p&&p!==root;p=p.parentElement){
      if(p.matches('.reply-container, .sub-comments'))depth++;}return depth;})(),
    author: text(e, '.author .name, .author-wrapper .name, .user-name'),
    text: text(e, '.content .note-text, .content'),
    likes: text(e, '.like .count, .like-wrapper .count'),
    date: text(e, '.date'),
    reply,
  };}).filter(e => e.text);
  const expanders = [];
  const controls = root.querySelectorAll('.show-more, .show-more-container, .more-replies, .load-more, .reply-more, .expand-replies, button, [role="button"]');
  for (const e of controls) {
    const label = (e.innerText || '').trim();
    if (!/^(?:展开|查看|加载)(?:\s*更多)?\s*(?:\d+\s*条)?\s*回复$/.test(label)
        || !visible(e) || e.closest('.comment-item .content')) continue;
    // 外层和内层同时匹配时只取最内层实际按钮。
    if ([...e.querySelectorAll('.show-more, button, [role="button"]')].some(c => (c.innerText || '').trim() === label)) continue;
    const thread = e.closest('.parent-comment')?.querySelector('.comment-item');
    if (!thread?.id) continue;
    const tag = 'reply-' + expanders.length;
    e.setAttribute('data-crawlbase-expand', tag);
    expanders.push({selector: '[data-crawlbase-expand="' + tag + '"]', text: label, root_id: thread.id});
  }
  return {url: location.href, page_title: document.title, blocked, login, cards,
    expanders,
    note: {title: text(root, '#detail-title, .title'), text: text(root, '#detail-desc, .desc'),
      author: text(root, '.author-container .username, .author .username'),
      date: text(root, '.bottom-container .date, .date'),
      comment_total: text(root, '.comments-container .total, .comments-el .total'), comments},
    comment_scroller: !!document.querySelector('.note-scroller'),
    no_comments: /还没有评论|暂无评论/.test(root.innerText || '')};
})()
