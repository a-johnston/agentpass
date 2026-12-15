import { marked } from 'marked';
import DOMPurify from 'dompurify';

function markdown(node, text) {
  const html = marked.parse(text, { async: false });
  node.innerHTML = DOMPurify.sanitize(html, {
    ALLOWED_TAGS: ['a','b','i','strong','em','p','h1','h2','h3','h4','ol','ul','li','pre','code','br','hr','blockquote','del','table','thead','tr','th','td','tbody'],
    ALLOWED_ATTR: ['href'], ALLOW_DATA_ATTR: false,
  });
  for (const link of node.querySelectorAll('a')) {
    if (!/^https?:\/\//i.test(link.getAttribute('href') || '')) link.removeAttribute('href');
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
  }
}

export function transcript(messages, scroll) {
  let current, following = true, frame;
  const tools = new Map();
  scroll.onscroll = () => { following = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 32; };
  function append(tag, cls, text = '') {
    document.getElementById('empty').hidden = true;
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = text;
    messages.append(el);
    return el;
  }
  function details(label) {
    const el = append('details', '');
    const summary = document.createElement('summary');
    summary.textContent = label;
    const body = document.createElement('pre');
    el.append(summary, body);
    return { el, summary, body };
  }
  function paint() {
    if (current?.dirty) {
      if (current.thought) current.node.textContent = current.text;
      else markdown(current.node, current.text);
      current.dirty = false;
    }
    if (following) scroll.scrollTop = scroll.scrollHeight;
  }
  function finish() { paint(); current = null; }
  function notice(text) { finish(); append('p', 'notice', text); }
  function update(u) {
    const kind = u.sessionUpdate;
    if (kind === 'agent_message_chunk' || kind === 'agent_thought_chunk') {
      if (u.content?.type !== 'text') return;
      const thought = kind === 'agent_thought_chunk';
      if (current?.thought !== thought) {
        finish();
        const node = thought ? details('Reasoning').body : append('div', 'reply');
        current = { node, thought, text: '' };
      }
      current.text += u.content.text;
      current.dirty = true;
    } else if (kind === 'tool_call' || kind === 'tool_call_update') {
      finish();
      if (!tools.has(u.toolCallId)) tools.set(u.toolCallId, details('Tool'));
      const tool = tools.get(u.toolCallId);
      tool.data = { ...tool.data, ...u };
      const { title, status, rawInput, rawOutput, content } = tool.data;
      tool.summary.textContent = `${title || 'Tool'} · ${(status || 'pending').replaceAll('_', ' ')}`;
      tool.el.classList.toggle('failure', status === 'failed');
      const output = content?.map(c => c.content?.text).filter(Boolean).join('\n');
      tool.body.textContent = [JSON.stringify(rawInput, null, 2), output || JSON.stringify(rawOutput, null, 2)]
        .filter(Boolean).join('\n\n');
    }
  }
  return (event, gap) => {
    if (gap) notice('Earlier activity is no longer available.');
    if (event.kind === 'user') { finish(); following = true; append('div', 'user', event.text); }
    if (event.kind === 'update') update(event.update);
    if (event.kind === 'omitted') notice('An oversized update was omitted.');
    if (event.kind === 'state' && event.state !== 'busy') {
      finish();
      for (const tool of tools.values()) {
        if (['pending','in_progress'].includes(tool.data.status)) tool.summary.textContent = `${tool.data.title || 'Tool'} · stopped`;
      }
      tools.clear();
      if (event.reason === 'cancelled') notice('Stopped.');
      if (event.reason === 'error') notice('The agent could not finish this turn.');
      if (event.reason === 'max_tokens') notice('The reply reached its token limit.');
    }
    if (!frame) frame = requestAnimationFrame(() => { frame = null; paint(); });
  };
}
