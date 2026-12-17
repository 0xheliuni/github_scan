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
