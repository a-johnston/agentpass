const $ = id => document.getElementById(id);
const limit = 16 * 1024 * 1024;

export function filePanel(api) {
  const status = text => { $('file-status').textContent = text; };
  function list(box, items) {
    const host = $(box);
    host.replaceChildren();
    if (!items.length) {
      const none = document.createElement('small');
      none.textContent = 'No files yet';
      host.append(none);
    }
    for (const item of items) {
      const row = document.createElement('div');
      row.className = 'file';
      const name = document.createElement('span');
      name.textContent = item.name;
      const size = document.createElement('small');
      size.textContent = item.size < 1024 ? `${item.size} B` : `${Math.ceil(item.size / 1024)} KB`;
      row.append(name, size);
      if (box === 'outbox') {
        const button = document.createElement('button');
        button.textContent = '↓';
        button.setAttribute('aria-label', `Download ${item.name}`);
        button.disabled = item.size > limit;
        button.onclick = async () => {
          try {
            const res = await api('outbox?name=' + encodeURIComponent(item.name));
            const link = document.createElement('a');
            link.href = URL.createObjectURL(await res.blob());
            link.download = item.name;
            link.click();
            setTimeout(() => URL.revokeObjectURL(link.href), 30000);
          } catch { status('Download failed. Refresh and try again.'); }
        };
        row.append(button);
      }
      host.append(row);
    }
  }
  async function refresh() {
    if ($('panel').hidden) return;
    try {
      const files = await (await api('files')).json();
      list('inbox', files.inbox);
      list('outbox', files.outbox);
    } catch { status('Could not refresh files.'); }
  }
  async function upload(files) {
    for (const file of files) {
      if (file.size > limit) { status('The limit is 16 MiB per file.'); break; }
      status(`Uploading ${file.name}…`);
      try {
        await api('inbox?name=' + encodeURIComponent(file.name), file);
        status('Added to /devbox/inbox.');
      } catch { status('Upload failed. Check for a duplicate name.'); break; }
    }
    await refresh();
  }
  $('files').onclick = $('close').onclick = () => {
    $('panel').hidden = !$('panel').hidden;
    $('files').setAttribute('aria-expanded', String(!$('panel').hidden));
    refresh();
  };
  $('refresh').onclick = () => { status(''); refresh(); };
  $('drop').onclick = () => $('picker').click();
  $('picker').onchange = () => { upload([...$('picker').files]); $('picker').value = ''; };
  $('drop').ondragover = e => { e.preventDefault(); $('drop').classList.add('over'); };
  $('drop').ondragleave = () => $('drop').classList.remove('over');
  $('drop').ondrop = e => { e.preventDefault(); $('drop').classList.remove('over'); upload([...e.dataTransfer.files]); };
  return refresh;
}
