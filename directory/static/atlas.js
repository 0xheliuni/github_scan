const $ = (query, host=document) => host.querySelector(query);
const all = (query, host=document) => [...host.querySelectorAll(query)];
all('[data-open]').forEach(button => button.addEventListener('click', () => {
  const dialog = document.getElementById(button.dataset.open);
  dialog.showModal();
}));
all('dialog').forEach(dialog => {
  $('[data-close]',dialog)?.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', e => {
    if(e.target === dialog) dialog.close();
  });
});
$('#menu')?.addEventListener('click', () => document.body.classList.toggle('show-nav'));
$('#overlay')?.addEventListener('click', () => document.body.classList.remove('show-nav'));
all('form[data-confirm]').forEach(f=>f.addEventListener('submit',e=>{if(!confirm(f.dataset.confirm))e.preventDefault()}));
all('select[data-auto]').forEach(el => el.addEventListener('change', () => el.form.requestSubmit()));
const summaries = all('.repo-summary');
if (summaries.length) {
  // Keep the full text in the link, and one floating copy outside the scrolling table.
  const preview = document.createElement('div');
  preview.className = 'repo-preview';
  preview.setAttribute('aria-hidden', 'true');
  const hide = () => preview.remove();
  for (const summary of summaries) {
    const link = summary.closest('a');
    const show = () => {
      const lines = [...summary.children];
      if (!lines.some(el => el.scrollWidth > el.clientWidth || el.scrollHeight > el.clientHeight)) return hide();
      lines.forEach(el => el.removeAttribute('title'));
      preview.replaceChildren(...lines.map(el => el.cloneNode(true)));
      const rect = summary.getBoundingClientRect();
      const width = document.documentElement.clientWidth;
      preview.scrollTop = 0;
      document.body.append(preview);
      const beside = rect.right + preview.offsetWidth <= width - 12;
      const below = innerHeight - rect.bottom;
      preview.style.maxHeight = `${beside ? innerHeight - 24 : Math.max(rect.top, below) - 12}px`;
      const left = beside ? rect.right : Math.min(rect.left, width - preview.offsetWidth - 12);
      const top = beside ? Math.min(rect.top, innerHeight - preview.offsetHeight - 12)
        : below >= rect.top ? rect.bottom : rect.top - preview.offsetHeight;
      preview.style.left = `${scrollX + Math.max(12, left)}px`;
      preview.style.top = `${scrollY + Math.max(12, top)}px`;
    };
    summary.addEventListener('pointerenter', e => { if (e.pointerType !== 'touch') show(); });
    summary.addEventListener('pointerleave', e => { if (!preview.contains(e.relatedTarget)) hide(); });
    link.addEventListener('focus', () => { if (link.matches(':focus-visible')) show(); });
    link.addEventListener('blur', hide);
  }
  preview.addEventListener('pointerleave', hide);
  document.addEventListener('keydown', e => { if (e.key === 'Escape') hide(); });
  summaries[0].closest('.table-wrap')?.addEventListener('scroll', hide);
  window.addEventListener('resize', hide);
}
all('[data-copy]').forEach(el => el.addEventListener('click',async ()=>{
  const link= new URL(el.dataset.copy,location.href).href;
  try {
    await navigator.clipboard.writeText(link);
    const label=el.innerHTML;
    el.textContent="链接已复制";
    setTimeout(()=>el.innerHTML=label,1800);
  } catch {window.prompt("复制报名链接",link)}
}));
all('.sync-form').forEach(form=>{
  const mode=$('[name=mode]',form);
  const query=$('[name=query]',form);
  const update=()=>{
    const topic=mode.value==='topic',refresh=mode.value==='refresh';
    query.disabled=refresh;
    query.parentNode.hidden=refresh;
    $('.query-name',form).textContent=topic?'GitHub 主题':'公开仓库';
    query.placeholder=topic?'例如 developer-tools':'例如 django/django';
    query.value='';
    $('.more',form).hidden=!topic;
    $('.refresh-tip',form).hidden=!refresh;
  };
  mode.addEventListener('change',update); update();
});
if(document.querySelector('[data-busy]'))setTimeout(()=>{
  if(!document.querySelector('dialog[open]'))location.reload();
},4000);
async function contactCheck(endpoint, scope, page = 1, auto = false) {
  const url = new URL(endpoint, location.href);
  url.searchParams.set('repo_page', page);
  const response = await fetch(url, {
    method: 'POST', mode: 'same-origin', redirect: 'error',
    body: new URLSearchParams({scope, auto: auto ? '1' : '0'}),
    headers: {'X-CSRFToken': $('#new-sync [name=csrfmiddlewaretoken]').value}
  });
  if (!response.ok) throw new Error('Check failed');
  const result = await response.json();
  if (result.quota) $('[data-quota]').textContent = 'GitHub API 上次剩余 ' + result.quota;
  return result;
}
const personFilter = $('[data-find-person]');
if (personFilter) {
  const people = all('[data-login]'), choice = $('[data-contact-filter]');
  const button = $('[data-check-people]'), note = $('[data-check-note]');
  let running = false, stop = false;
  const byName = () => {
    const term = personFilter.value.trim().toLowerCase().replace(/^@/, '');
    return people.filter(row => row.dataset.login.toLowerCase().includes(term));
  };
  const pending = () => byName().filter(row => row.dataset.state === 'unknown');
  function filterPeople() {
    const matches = new Set(byName());
    for (const row of people) row.hidden = !matches.has(row) || !!choice.value && choice.value !== row.dataset.state;
    const visible = people.filter(row => !row.hidden).length;
    const left = pending().length;
    $('[data-matched]').textContent = `匹配 ${visible} 人 · 待检查 ${left} 人`;
    const empty = $('[data-no-people]');
    empty.hidden = !!visible;
    empty.textContent = running ? '正在检查公开资料，结果会逐个显示…' : left && choice.value ?
      '已检查的账号中暂无匹配项，可继续检查。' : '本页未找到匹配账号，试试其他条件或翻页。';
    button.disabled = running ? stop : !left;
    $('span', button).textContent = running ? (stop ? '正在暂停…' : '暂停检查') :
      left ? `检查 ${Math.min(10, left)} 人` : '检查完成';
  }
  async function checkPeople() {
    if (running) { stop = true; filterPeople(); return; }
    const queue = pending().slice(0, 10);
    if (!queue.length) return;
    running = true; stop = false; filterPeople();
    let error = '';
    try {
      for (const [i, row] of queue.entries()) {
        if (stop) break;
        note.textContent = `正在检查 @${row.dataset.login} · ${i+1}/${queue.length}`;
        const data = await contactCheck(row.dataset.check, 'profile');
        if (data.state) {
          row.dataset.state = data.state;
          $('[data-contact-badge]', row).textContent = data.badge;
        }
        filterPeople();
        if (data.error) error = data.error;
        if (data.paused) break;
      }
    } catch {
      error = '检查中断，请刷新页面后重试。';
    } finally {
      running = false;
      note.textContent = error || (stop ? '已暂停。' : pending().length ? '本批检查完成，可继续检查。' : '检查完成。');
      filterPeople();
    }
  }
  personFilter.addEventListener('input', () => { stop = running; filterPeople(); });
  choice.addEventListener('change', () => {
    const update = href => {
      const url = new URL(href, location.href);
      if (choice.value) url.searchParams.set('contact', choice.value);
      else url.searchParams.delete('contact');
      return url.href;
    };
    history.replaceState(null, '', update(location.href));
    for (const a of [...people, ...all('[data-roster-page]')]) a.href = update(a.href);
    note.textContent = '';
    filterPeople();
    if (!running && ['found','none'].includes(choice.value)) checkPeople();
  });
  button.addEventListener('click', checkPeople);
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); else filterPeople(); });
  filterPeople();
  if (['found','none'].includes(choice.value) && pending().length === people.length) checkPeople();
}
const scanPanel = $('[data-project-check]');
if (scanPanel) {
  const button = $('[data-check-projects]'), note = $('[data-scan-note]'), results = $('[data-results]');
  const sources = all('[data-scope]', scanPanel).map(row => ({row, done: false}));
  let scanning = false, stop = false;
  async function scanProjects(auto) {
    if (scanning) { stop = true; button.disabled = true; $('span', button).textContent = '正在暂停…'; return; }
    scanning = true; stop = false;
    $('span', button).textContent = '暂停检查';
    note.textContent = '正在核对项目来源…';
    const errors = new Set();
    const queue = sources.filter(src => !src.done);
    // Round-robin: neither source has to wait for a full page of the other.
    try {
      for (const src of queue) src.steps = 0;
      while (!stop && queue.length) {
        const src = queue.shift(), row = src.row, label = $('b', row);
        label.textContent = '检查中…';
        const data = await contactCheck(scanPanel.dataset.projectCheck, row.dataset.scope, row.dataset.page, auto);
        if (data.html != null) results.innerHTML = data.html;
        if (data.state === 'hold') {
          results.replaceChildren();
          errors.add('本人已说明请勿联系，已停止检查。');
          button.hidden = true;
          label.textContent = '已停止'; break;
        }
        if (data.error) errors.add(data.error);
        if (data.checked == null) label.textContent = '未完成';
        else {
          src.done = data.checked === data.total && !data.error;
          label.textContent = `${data.checked}/${data.total}` + (data.more ? ' · 还有下一页' : '');
          if (!data.error && !src.done && ++src.steps < 3 && (!auto || data.checked < 3)) queue.push(src);
        }
        if (data.paused) break;
      }
    } catch {
      errors.add('检查中断，请重试。');
    } finally {
      scanning = false;
      const done = sources.every(src => src.done);
      button.disabled = done;
      $('span', button).textContent = done ? '本页已查完' : errors.size ? '重新检查' : '继续检查';
      note.textContent = [...errors].join('；') || (stop ? '已暂停。' : done ?
        (results.childElementCount ? '本页检查完成，已与公开主页去重。' : '本页未发现额外的个人社交链接。') :
        '还有仓库未检查，可继续检查下一批。');
    }
  }
  button.addEventListener('click', () => scanProjects(false));
  if (!scanPanel.hasAttribute('data-paused')) scanProjects(true);
}
all('[data-ask]').forEach(b=>b.addEventListener('click',e=>{if(!confirm(b.dataset.ask)) e.preventDefault()}));
const planForm=$('[data-plan]');
if(planForm){
  const fields=planForm.elements;
  const refresh=()=>{
    const discovery=fields.mode.value==='topic', daily=fields.cadence.value==='daily';
    all('[data-discovery]',planForm).forEach(el=>el.hidden=!discovery);
    $('[data-at]',planForm).hidden=!daily;
    $('[data-every]',planForm).hidden=daily;
    all('[data-discovery], [data-at], [data-every]',planForm).forEach(group=>all('input',group).forEach(input=>input.disabled=group.hidden));
    const max=Math.min(1000,Math.max(1,Number(fields.limit.value)));
    const perNew=fields.readmes.checked?2:1;
    const estimate=discovery?`${Math.ceil(max/100)} Search + ${Math.min(max,Number(fields.daily_limit.value))*perNew} Core`:`${max*(fields.mode.value==='sources'?2:1)} Core`;
    $('[data-estimate]',planForm).textContent=`每轮参考用量：${estimate}。按整页结果、无重复估算，不含查询拆分和重试。`;
  };
  planForm.addEventListener('input',refresh);refresh();
}
const params = new URLSearchParams(location.search);
if (params.get('add') === 'manual') $('#add-manual')?.showModal();
if (params.get('new') === '1') $('#new-campaign')?.showModal();
const picker = $('[data-template]');
if (picker) {
  const body = picker.form.elements.body || $('[data-copy-body]', picker.form);
  let previous = picker.value;
  picker.addEventListener('change', () => {
    if (picker.value) {
      if (body.value && !confirm('用模板替换当前内容？')) {
        picker.value = previous;
        return;
      }
      body.value = $('#tpl-' + picker.value).content.textContent;
      body.dispatchEvent(new Event('input'));
      body.focus();
    }
    previous = picker.value;
  });
  const checkLength = () => body.setCustomValidity(body.value.length > body.maxLength ? '填入变量后超过 2,000 字，请缩短内容。' : '');
  body.addEventListener('input', checkLength);
  checkLength();
}
const editor = $('[data-template-editor]');
if (editor) {
  const body = editor.elements.body;
  const sample = {project:'demo/toolkit', campaign:'Open-source interviews', purpose:'A 20-minute developer interview.', signup_url:'https://example.org/join/demo/'};
  const preview = () => {
    $('[data-preview]').textContent = body.value.replace(/{{\s*(project|campaign|purpose|signup_url)\s*}}/g, (_, key) => sample[key]) || '输入消息内容或选择下方示例，查看变量替换效果。';
  };
  all('[data-variable]').forEach(button => button.addEventListener('click', () => {
    body.setRangeText('{{' + button.dataset.variable + '}}', body.selectionStart, body.selectionEnd, 'end');
    body.focus(); preview();
  }));
  all('[data-example]').forEach(button => button.addEventListener('click', () => {
    if (body.value && !confirm('用示例替换当前内容？')) return;
    body.value = button.dataset.example;
    if (!editor.elements.name.value) editor.elements.name.value = button.textContent;
    preview();
  }));
  body.addEventListener('input', preview); preview();
}
const resultForm = $('[data-result]');
if (resultForm) {
  const kind = resultForm.elements.kind, fields = $('[data-manual]', resultForm);
  const refresh = () => {
    resultForm.elements.note.required = kind.value === 'note';
    if (!fields) return;
    fields.hidden = kind.value !== 'manual';
    all('input, select, textarea, button', fields).forEach(el => el.disabled = fields.hidden);
  };
  kind.addEventListener('change', refresh); refresh();
  resultForm.addEventListener('submit', event => {
    if (kind.value === 'declined' && !confirm('确认记录对方拒绝？该联系将暂停，未发送的邀请会被取消。')) event.preventDefault();
  });
  $('[data-copy-text]', resultForm)?.addEventListener('click', async () => {
    const body = $('[data-copy-body]', resultForm), status = $('[data-copy-status]', resultForm);
    if (!body.value.trim()) { status.textContent = '请先填写文案。'; body.focus(); return; }
    if (!body.reportValidity()) return;
    try {
      await navigator.clipboard.writeText(body.value);
      status.textContent = '已复制，未发送。';
    } catch {
      body.focus(); body.select(); status.textContent = '已选中文案，请手动复制。';
    }
  });
}
const acc=$('[data-account]');
if(acc){
  const change=()=>{
    const type=acc.elements.channel.value;
    $('[data-identity]',acc).textContent={email:'SMTP 发件邮箱',telegram:'Bot 用户名',discord:'Application ID'}[type];
    $('[data-verifier]',acc).textContent=type==='discord'?'应用公钥（64 位十六进制）':'Webhook secret_token（32–128 位）';
    all('[data-token]',acc).forEach(label=>{label.hidden=type==='email';$('input',label).disabled=label.hidden;});
  };
  acc.elements.channel.addEventListener('change',change); change();
}
const linkForm=$('#new-link form');
if(linkForm){
  const update=()=>{
    const el=linkForm.elements.url, team=linkForm.elements.platform.value==='team_email';
    el.type=team?'email':'url'; el.pattern=team?'.+@.+':'https://.+';
    el.placeholder=team?'partnerships@example.org':'https://';
    $('[data-team-note]',linkForm).hidden=!team;
    $('[data-channel-label]',linkForm).textContent=team?'团队合作邮箱':'入口链接';
    if(team) linkForm.elements.kind.value='form';
  };
  linkForm.elements.platform.addEventListener('change',update);update();
}
