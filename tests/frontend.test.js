const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const { webcrypto } = require('node:crypto');

function app() {
  const nodes = {};
  const q = s => nodes[s] ??= {
    dataset: {}, classList: {toggle(){},remove(){},add(){}}, value: '', style: {},
    focus(){}, appendChild(){}, querySelector(){return null;},
    addEventListener(type, handler){this[type] = handler;},
  };
  const api = {
    init: async () => ({config: {default_download_dir:'A',default_connections:16},
      tasks:[],aria2:{ok:true}}),
    save_config: async config => ({config}),
    get_browser_integration_status:async()=>null,
  };
  const ctx = {document:{documentElement:q('html'),querySelector:q,
      querySelectorAll:s=>s==='[data-hf-count]'?[q('four')]:[],
      addEventListener(){}, createElement(){return q('x')}, getElementById:q},
    navigator:{language:'zh-CN'}, pywebview:{api}, matchMedia:()=>({addEventListener(){}}),
    console,setTimeout(){},URL};
  q('four').dataset.hfCount = '4';
  ctx.window=ctx;
  vm.createContext(ctx);
  for (const file of ['i18n','app'])
    vm.runInContext(fs.readFileSync('src/frontend/js/'+file+'.js','utf8'),ctx);
  return {ctx, api, q};
}

test('config updates next task, preserves zero, and rerenders connection state', async () => {
  const {ctx,q}=app();
  await ctx.bootstrap();
  assert.equal(q('#connText').textContent,'已连接');
  ctx.openSettings();
  q('#cfgDownloadDir').value='B';
  q('#cfgConnections').value='4';
  q('#cfgSeedTime').value='0';
  q('#cfgLanguage').value='en';
  await ctx.saveConfig();
  ctx.openNewTask();
  assert.equal(q('#connText').textContent,'Connected');
  assert.equal(q('#taskSaveDir').value,'B');
  assert.equal(q('#taskConnections').value,4);
  ctx.openSettings();
  assert.equal(q('#cfgSeedTime').value,0);
  ctx.applySeedPreset('none');
  await ctx.saveConfig();
  ctx.openSettings();
  assert.equal(q('#seedAdv').hidden,true);
  ctx.applySeedPreset('standard');
  assert.equal(q('#seedAdv').hidden,false);
});

test('HF shortcut, double-click lock and partial failures', async () => {
  const {ctx,q,api}=app();
  await ctx.bootstrap();
  ctx.openNewTask();
  q('#taskUrls').value='https://huggingface.co/a\nhttps://huggingface.co/b';
  q('#taskUrls').input();
  assert.equal(q('#hfOptions').hidden,false);
  q('four').click();
  let calls = 0;
  api.create_task=async p=>{
    calls++;
    assert.equal(p.splits,4);
    assert.equal(p.connections,4);
    return {count:1,failed:[{index:1,error:'offline'}]};
  };
  await Promise.all([ctx.submitTask(),ctx.submitTask()]);
  assert.equal(calls,1);
  assert.equal(q('#taskUrls').value,'https://huggingface.co/b');
  assert.equal(q('#btnSubmitTask').disabled,false);
});

test('BT stale metadata is ignored and share ratio uses uploaded bytes',async()=>{
  const {ctx,q,api}=app();
  await ctx.bootstrap();
  api.parse_torrent_file=async()=>({is_multi:false,files:[]});
  ctx.setTorrentChip('first');
  const pending=ctx.loadTorrentFiles('first',1);
  ctx.setTorrentChip('second');
  await pending;
  assert.equal(q('#btnSubmitTask').disabled,true);
  assert.match(ctx.btMetaText({is_bittorrent:true,status:'complete',total_length:100,
    completed_length:100,upload_length:25}),/0\.25/);
});

async function intercept(failure) {
  const calls=[];
  const noop={addListener(){}};
  let listener;
  const record = async name=>{
    calls.push(name);
    if (failure===name) throw Error(name);
  };
  const chrome = {
    runtime:{id:'test',onInstalled:noop,onMessage:noop,sendNativeMessage:(h,m,cb)=>{
      calls.push(m.type);
      if (failure===m.type || (failure==='unknown' && ['activate','check'].includes(m.type)))
        return cb({ok:false,error:'offline'});
      cb({ok:true,engine:'1.37',gid:m.gid,status:'active'});
    }},
    storage:{local:{get:async()=>({intercept:true})}},contextMenus:{onClicked:noop},
    notifications:{create(){}},downloads:{onCreated:{addListener:l=>{listener=l;}},
      pause:()=>record('pause'),resume:()=>record('resume'),cancel:()=>record('cancel')},
  };
  vm.runInNewContext(fs.readFileSync('src/extension/background.js','utf8'),
    {chrome,setTimeout,clearTimeout,crypto:webcrypto,URL});
  await listener({id:10,state:'in_progress',url:'https://example.test/test.bin'});
  return calls;
}

test('browser keeps the original on offline or pause failure',async()=>{
  assert.deepEqual(await intercept('ping'),['ping']);
  assert.deepEqual(await intercept('pause'),['ping','pause']);
  assert.deepEqual(await intercept('prepare'),['ping','pause','prepare','resume']);
});
test('browser cancels only after confirmed activation',async()=>{
  assert.deepEqual(await intercept(),['ping','pause','prepare','activate','cancel']);
  assert.deepEqual(await intercept('unknown'),['ping','pause','prepare','activate','check']);
  assert.deepEqual(await intercept('activate'),['ping','pause','prepare','activate','check','cancel']);
  assert.deepEqual(await intercept('cancel'),['ping','pause','prepare','activate','cancel']);
});
