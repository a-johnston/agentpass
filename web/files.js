const $ = id => document.getElementById(id);
const limit = 16 * 1024 * 1024;

export function filePanel(api, uploadFile) {
  const status = text => { $('file-status').textContent = text; };
  const recent = new Set();
  let queue = Promise.resolve();
  let revision = 0;

  function rowFor(file, label) {
    const row = document.createElement('div');
    row.className = 'file';
    const name = document.createElement('span');
    name.textContent = file.name;
    const detail = document.createElement('small');
    detail.textContent = label;
    row.append(name, detail);
    return { row, detail };
  }

  function showFile(box, file) {
    const size = file.size < 1024 ? `${file.size} B` : `${Math.ceil(file.size / 1024)} KB`;
    const { row } = rowFor(file, size);
    if (box === 'outbox') {
      const button = document.createElement('button');
      button.textContent = '↓';
      button.setAttribute('aria-label', `Download ${file.name}`);
      button.disabled = file.size > limit;
      button.onclick = async () => {
        status('');
        try {
          const res = await api('outbox?name=' + encodeURIComponent(file.name));
          const link = document.createElement('a');
          link.href = URL.createObjectURL(await res.blob());
          link.download = file.name;
          link.click();
          setTimeout(() => URL.revokeObjectURL(link.href), 30000);
        } catch { status('Download failed. Refresh and try again.'); }
      };
      row.append(button);
    } else if (recent.has(file.name)) {
      const check = document.createElement('small');
      check.className = 'sent';
      check.setAttribute('role', 'img');
      check.setAttribute('aria-label', 'Uploaded');
      check.textContent = '✓';
      row.append(check);
    }
    return row;
  }

  let inbox = [];
  function showInbox() {
    $('inbox').replaceChildren(...inbox.map(file => showFile('inbox', file)));
  }
  async function refresh() {
    if ($('panel').hidden) return;
    const current = ++revision;
    try {
      const files = await (await api('files')).json();
      if (current !== revision) return;
      status('');
      inbox = files.inbox;
      showInbox();
      $('outbox').replaceChildren(...files.outbox.map(file => showFile('outbox', file)));
      if (!files.outbox.length) {
        const none = document.createElement('small');
        none.textContent = 'No files yet';
        $('outbox').append(none);
      }
    } catch { if (current === revision) status('Could not refresh files.'); }
  }

  function enqueue(files) {
    for (const file of files) {
      const { row, detail } = rowFor(file, 'Queued');
      $('uploads').append(row);
      queue = queue.then(async () => {
        detail.textContent = 'Uploading…';
        try {
          if (file.size > limit) throw Error('Too large');
          await uploadFile(file, text => { detail.textContent = text; });
        } catch {
          detail.className = 'failure';
          detail.textContent = file.size > limit ? 'Over 16 MiB' : 'Upload failed. Check for a duplicate name.';
          setTimeout(() => row.remove(), 8000);
          return;
        }
        // A 201 means the guest has the file, not merely that the browser sent it.
        revision++;
        row.remove();
        if (!inbox.some(item => item.name === file.name)) inbox.push({ name: file.name, size: file.size });
        recent.add(file.name);
        showInbox();
        setTimeout(() => { recent.delete(file.name); showInbox(); }, 4000);
      });
    }
    queue = queue.then(refresh);
  }

  $('files').onclick = () => {
    $('panel').hidden = !$('panel').hidden;
    $('files').setAttribute('aria-expanded', String(!$('panel').hidden));
    refresh();
  };
  $('refresh').onclick = refresh;
  $('drop').onclick = () => $('picker').click();
  $('picker').onchange = () => { enqueue($('picker').files); $('picker').value = ''; };
  $('drop').ondragover = e => { e.preventDefault(); $('drop').classList.add('over'); };
  $('drop').ondragleave = () => $('drop').classList.remove('over');
  $('drop').ondrop = e => { e.preventDefault(); $('drop').classList.remove('over'); enqueue(e.dataTransfer.files); };
  return refresh;
}
