// 死活题题库编辑：局面 + 目标点 + 多条参考变化
const COL = 'ABCDEFGHJKLMNOPQRST';
const canvas = document.getElementById('editor-board');
const ctx = canvas.getContext('2d');

function el(id){ return document.getElementById(id); }
function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch])); }
function colorCn(c){ return c === 'BLACK' ? '黑' : (c === 'WHITE' ? '白' : '-'); }
function coordStr(x, y, size){ return COL[x] + (size - y); }

let problems = [];
let state = newState(9);

function newState(size){
  return {
    id: '', name: '', difficulty: '入门', solver: 'BLACK', size,
    goal: 'capture', hint: '', target: null,
    board: Array.from({length: size}, () => Array(size).fill('.')),
    lines: [[]], lineIndex: 0, tool: 'black',
    source: '', overridden: false, loadedKind: 'new'
  };
}

async function getJson(url){
  try {
    const r = await fetch(url);
    const d = await r.json();
    if(!r.ok) return {error: d.error || ('HTTP ' + r.status)};
    return d;
  } catch(e) { return {error: '网络错误'}; }
}

async function post(url, obj){
  try {
    const r = await fetch(url, {
      method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(obj || {})
    });
    let d = {};
    try { d = await r.json(); } catch(e) {}
    if(!r.ok) d.error = d.error || ('HTTP ' + r.status);
    return d || {};
  } catch(e) { return {error: '网络错误'}; }
}

let toastTimer = null;
function toast(text, cls){
  const box = el('toast');
  box.textContent = text;
  box.className = 'toast show' + (cls ? ' ' + cls : '');
  if(toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.className = 'toast'; }, 2800);
}
function hint(text, cls){
  const box = el('edit-hint');
  box.textContent = text || '';
  box.className = 'hintbar' + (cls ? ' ' + cls : '');
}

async function loadList(){
  const d = await getJson('/api/study/problems');
  if(d.error){ toast(d.error, 'bad'); return; }
  problems = d.problems || [];
  el('store-file').textContent = d.store_file || '--';
  const current = el('problem-list').value || state.id;
  el('problem-list').innerHTML = '<option value="">— 新建题目 —</option>' +
    problems.map(p => {
      const mark = p.source === 'custom' ? (p.overridden ? '［覆盖］' : '［自定义］') : '［内置］';
      return '<option value="' + esc(p.id) + '">' + mark + ' ' + esc(p.difficulty) + ' · ' +
        esc(p.name) + '（' + p.mo_count + ' 手）</option>';
    }).join('');
  if(current && problems.some(p => p.id === current)) el('problem-list').value = current;
  if(d.load_error) toast(d.load_error, 'bad');
}

async function loadProblem(id){
  const d = await getJson('/api/study/problem?id=' + encodeURIComponent(id));
  if(d.error){ toast('载入失败：' + d.error, 'bad'); return; }
  const p = d.problem;
  const size = Number(p.size);
  state = {
    id: p.id, name: p.name || '', difficulty: p.difficulty || '入门',
    solver: p.solver || 'BLACK', size, goal: p.goal || 'solve',
    hint: p.hint || '', target: Array.isArray(p.target) ? p.target.slice() : null,
    board: Array.from({length:size}, (_, y) => Array.from({length:size},
      (_, x) => (p.board && p.board[y] ? p.board[y][x] : '.') || '.')),
    lines: (p.lines || []).map(line => line.map(ply => [ply[0], Number(ply[1]), Number(ply[2])])),
    lineIndex: 0, tool: 'black', source: p.source || '', overridden: false,
    loadedKind: (p.source || '').startsWith('SGF') ? 'imported' :
      ((p.source || '').startsWith('JSON') ? 'imported' : 'builtin')
  };
  if(!state.lines.length) state.lines = [[]];
  const summary = problems.find(x => x.id === id);
  state.overridden = !!(summary && summary.overridden);
  state.loadedKind = summary && summary.source === 'custom' ? 'custom' : 'builtin';
  el('problem-list').value = id;
  fillForm();
  renderAll();
  hint('题目已载入。保存后会写入用户题库；覆盖内置题可随时删除覆盖恢复原题。', 'ok');
}

function fillForm(){
  el('e-id').value = state.id;
  el('e-name').value = state.name;
  el('e-difficulty').value = state.difficulty;
  el('e-solver').value = state.solver;
  el('e-size').value = state.size;
  el('e-goal').value = state.goal;
  el('e-hint').value = state.hint;
  el('e-source').value = state.source;
  updateTargetLabel();
  updateSourceBadge();
}

function readFields(){
  state.id = el('e-id').value.trim();
  state.name = el('e-name').value.trim();
  state.difficulty = el('e-difficulty').value.trim() || '未分级';
  state.solver = el('e-solver').value === 'WHITE' ? 'WHITE' : 'BLACK';
  state.goal = el('e-goal').value.trim() || 'solve';
  state.hint = el('e-hint').value.trim();
}

function updateTargetLabel(){
  el('e-target').value = state.target
    ? (coordStr(state.target[0], state.target[1], state.size) + '（' + state.target[0] + ',' + state.target[1] + '）')
    : '未设置（可选）';
}
function updateSourceBadge(){
  const badge = el('source-badge');
  if(!state.id){ badge.textContent = '新题'; badge.className = 'badge ready'; }
  else if(state.overridden){ badge.textContent = '自定义覆盖'; badge.className = 'badge'; }
  else if(state.loadedKind === 'custom' || state.loadedKind === 'imported'){ badge.textContent = '自定义题'; badge.className = 'badge playing'; }
  else { badge.textContent = '内置题'; badge.className = 'badge'; }
}

function renderAll(){
  renderTools();
  renderLines();
  drawBoard();
  updateTargetLabel();
  updateSourceBadge();
}

function renderTools(){
  document.querySelectorAll('.toolbtn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tool === state.tool);
  });
}

function renderLines(){
  if(!state.lines.length) state.lines = [[]];
  state.lineIndex = Math.max(0, Math.min(state.lineIndex, state.lines.length - 1));
  el('line-list').innerHTML = state.lines.map((line, i) =>
    '<option value="' + i + '">变化 ' + (i + 1) + '（' + line.length + ' 手）</option>').join('');
  el('line-list').value = String(state.lineIndex);
  el('line-count').textContent = (state.lineIndex + 1) + ' / ' + state.lines.length;
  const line = state.lines[state.lineIndex] || [];
  const nextChar = line.length % 2 === 0 ? state.solver[0] : (state.solver === 'BLACK' ? 'W' : 'B');
  el('line-hint').textContent = '当前变化 ' + (state.lineIndex + 1) + '，下一步：' +
    (nextChar === state.solver[0] ? '做题方（' + colorCn(state.solver) + '）' : '对手（' +
      colorCn(state.solver === 'BLACK' ? 'WHITE' : 'BLACK') + '）') +
    '。解答落子会按黑白交替追加。';
  el('moveline').innerHTML = line.length ? line.map((ply, i) =>
    '<span class="movechip ' + (ply[0] === 'B' ? 'b' : 'w') + '">' +
      (i + 1) + '. ' + (ply[0] === 'B' ? '黑' : '白') + ' ' +
      coordStr(ply[1], ply[2], state.size) + '</span>').join('') : '暂无落子';
  el('line-delete').disabled = state.lines.length <= 1;
}

function drawBoard(){
  const N = state.size, W = canvas.width, pad = W * 0.1;
  const step = (W - pad * 2) / (N - 1);
  ctx.clearRect(0, 0, W, W);
  ctx.fillStyle = '#e8c892'; ctx.fillRect(0, 0, W, W);
  ctx.strokeStyle = '#5a4326'; ctx.lineWidth = 1.3;
  for(let i = 0; i < N; i++){
    const p = pad + i * step;
    ctx.beginPath(); ctx.moveTo(pad, p); ctx.lineTo(W - pad, p); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(p, pad); ctx.lineTo(p, W - pad); ctx.stroke();
  }
  ctx.fillStyle = '#3a2c17';
  let stars = [];
  if(N >= 13){
    const c = (N - 1) / 2, off = 3;
    for(const x of [off, c, N - 1 - off]) for(const y of [off, c, N - 1 - off]) stars.push([x, y]);
  } else if(N >= 5){ const c = (N - 1) / 2; stars = [[c, c]]; }
  for(const [x, y] of stars){
    ctx.beginPath(); ctx.arc(pad + x * step, pad + y * step, Math.max(2, step * 0.09), 0, 7); ctx.fill();
  }
  ctx.fillStyle = '#8a7444'; ctx.font = Math.max(10, step * 0.34) + 'px system-ui';
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  for(let i = 0; i < N; i++){
    ctx.fillText(COL[i], pad + i * step, pad * 0.5);
    ctx.fillText(String(N - i), pad * 0.5, pad + i * step);
  }

  if(state.target){
    const [tx, ty] = state.target;
    ctx.save(); ctx.strokeStyle = '#d43b3b'; ctx.lineWidth = 2.5; ctx.setLineDash([6, 4]);
    ctx.beginPath(); ctx.arc(pad + tx * step, pad + ty * step, step * 0.62, 0, 7); ctx.stroke();
    ctx.restore();
  }

  const R = step * 0.46;
  for(let y = 0; y < N; y++) for(let x = 0; x < N; x++){
    const c = state.board[y][x];
    if(c !== 'X' && c !== 'O') continue;
    drawStone(x, y, c === 'X' ? 1 : 2, R, pad, step);
  }

  const line = state.lines[state.lineIndex] || [];
  line.forEach((ply, index) => {
    const colorNum = ply[0] === 'B' ? 1 : 2;
    drawStone(ply[1], ply[2], colorNum, R * 0.92, pad, step, String(index + 1));
  });
  if(line.length){
    const last = line[line.length - 1];
    ctx.beginPath(); ctx.strokeStyle = '#2bd46f'; ctx.lineWidth = 3;
    ctx.arc(pad + last[1] * step, pad + last[2] * step, R * 0.6, 0, 7); ctx.stroke();
  }
  const nextColor = line.length % 2 === 0 ? colorCn(state.solver) :
    colorCn(state.solver === 'BLACK' ? 'WHITE' : 'BLACK');
  el('edit-boardfoot').textContent = '局面：' + state.size + ' 路 · 当前变化 ' +
    (state.lineIndex + 1) + ' · ' + line.length + ' 手 · 下一步 ' + nextColor;
}

function drawStone(x, y, colorNum, radius, pad, step, label){
  const cx = pad + x * step, cy = pad + y * step;
  const g = ctx.createRadialGradient(cx - radius / 3, cy - radius / 3, radius / 6, cx, cy, radius);
  if(colorNum === 1){ g.addColorStop(0, '#525866'); g.addColorStop(1, '#0b0d12'); }
  else { g.addColorStop(0, '#ffffff'); g.addColorStop(1, '#cfd6e4'); }
  ctx.beginPath(); ctx.fillStyle = g; ctx.arc(cx, cy, radius, 0, 7); ctx.fill();
  ctx.strokeStyle = 'rgba(0,0,0,.28)'; ctx.lineWidth = 1; ctx.stroke();
  if(label){
    ctx.fillStyle = colorNum === 1 ? '#fff' : '#111';
    ctx.font = 'bold ' + Math.max(9, radius * 0.9) + 'px system-ui';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText(label, cx, cy + 0.5);
  }
}

function boardPoint(ev){
  const N = state.size, W = canvas.width, pad = W * 0.1, step = (W - pad * 2) / (N - 1);
  const rect = canvas.getBoundingClientRect();
  const px = (ev.clientX - rect.left) / rect.width * W;
  const py = (ev.clientY - rect.top) / rect.height * W;
  const x = Math.round((px - pad) / step), y = Math.round((py - pad) / step);
  if(x < 0 || y < 0 || x >= N || y >= N) return null;
  const cx = pad + x * step, cy = pad + y * step;
  if(Math.hypot(px - cx, py - cy) > step * 0.48) return null;
  return [x, y];
}

function placeOnBoard(x, y){
  if(state.tool === 'black' || state.tool === 'white' || state.tool === 'erase'){
    state.board[y][x] = state.tool === 'black' ? 'X' : (state.tool === 'white' ? 'O' : '.');
    drawBoard();
    return;
  }
  if(state.tool === 'target'){
    if(state.target && state.target[0] === x && state.target[1] === y) state.target = null;
    else state.target = [x, y];
    updateTargetLabel(); drawBoard();
    return;
  }
  if(state.tool === 'solution'){
    const line = state.lines[state.lineIndex];
    if(state.board[y][x] !== '.'){ toast('解答落子不能在初始棋子上', 'bad'); return; }
    if(line.some(ply => ply[1] === x && ply[2] === y)){ toast('当前变化已有这一手', 'bad'); return; }
    const color = line.length % 2 === 0 ? state.solver[0] : (state.solver === 'BLACK' ? 'W' : 'B');
    line.push([color, x, y]);
    renderLines(); drawBoard();
  }
}

// ---------------------------------------------------------------- 事件
canvas.addEventListener('click', ev => {
  const point = boardPoint(ev);
  if(point) placeOnBoard(point[0], point[1]);
});

document.querySelectorAll('.toolbtn').forEach(btn => {
  btn.onclick = () => { state.tool = btn.dataset.tool; renderTools(); };
});

el('line-list').onchange = () => {
  state.lineIndex = Number(el('line-list').value) || 0;
  renderLines(); drawBoard();
};
el('line-new').onclick = () => {
  state.lines.push([]);
  state.lineIndex = state.lines.length - 1;
  renderLines(); drawBoard();
};
el('line-copy').onclick = () => {
  const copy = state.lines[state.lineIndex].map(ply => ply.slice());
  state.lines.push(copy);
  state.lineIndex = state.lines.length - 1;
  renderLines(); drawBoard();
};
el('line-undo').onclick = () => {
  state.lines[state.lineIndex].pop();
  renderLines(); drawBoard();
};
el('line-clear').onclick = () => {
  if(!confirm('清空当前变化的全部解答落子？')) return;
  state.lines[state.lineIndex] = [];
  renderLines(); drawBoard();
};
el('line-delete').onclick = () => {
  if(state.lines.length <= 1) return;
  if(!confirm('删除当前变化？')) return;
  state.lines.splice(state.lineIndex, 1);
  state.lineIndex = Math.max(0, state.lineIndex - 1);
  renderLines(); drawBoard();
};

el('e-solver').onchange = () => {
  readFields();
  const solverChar = state.solver[0];
  const other = state.solver === 'BLACK' ? 'W' : 'B';
  state.lines.forEach(line => line.forEach((ply, i) => { ply[0] = i % 2 === 0 ? solverChar : other; }));
  renderAll();
};
el('e-size').onchange = () => {
  const size = Number(el('e-size').value);
  if(!Number.isInteger(size) || size < 2 || size > 25){
    toast('棋盘尺寸必须在 2 到 25 之间', 'bad');
    el('e-size').value = state.size;
    return;
  }
  if(size === state.size) return;
  if(!confirm('修改棋盘尺寸会清空当前局面的棋子、目标点和所有解答变化，继续吗？')){
    el('e-size').value = state.size;
    return;
  }
  state.size = size;
  state.board = Array.from({length:size}, () => Array(size).fill('.'));
  state.target = null;
  state.lines = [[]];
  state.lineIndex = 0;
  renderAll();
};
['e-id','e-name','e-difficulty','e-goal','e-hint'].forEach(id => {
  el(id).addEventListener('input', () => { readFields(); updateSourceBadge(); });
});

async function saveProblem(){
  readFields();
  if(!state.name){ toast('请填写题目名称', 'bad'); el('e-name').focus(); return; }
  const lines = state.lines.filter(line => line.length)
    .map(line => line.map(ply => [ply[0], ply[1], ply[2]]));
  if(!lines.length){ toast('至少需要一条非空解答变化', 'bad'); return; }
  const payload = {
    id: state.id, name: state.name, difficulty: state.difficulty,
    size: state.size, board: state.board.map(row => row.join('')),
    solver: state.solver, target: state.target, goal: state.goal,
    hint: state.hint, lines, source: state.source || '手工编辑'
  };
  el('save-btn').disabled = true; el('save-btn2').disabled = true;
  const d = await post('/api/study/problems/save', {problem: payload});
  el('save-btn').disabled = false; el('save-btn2').disabled = false;
  if(d.error){ toast('保存失败：' + d.error, 'bad'); return; }
  const pid = d.problem.id;
  await loadList();
  await loadProblem(pid);
  toast('题目已保存', 'ok');
  hint('已保存到用户题库。你可以在死活题改卷页立即选择这道题。', 'ok');
}

el('save-btn').onclick = saveProblem;
el('save-btn2').onclick = saveProblem;
el('new-btn').onclick = () => {
  const size = Number(el('e-size').value) || 9;
  state = newState(size >= 2 && size <= 25 ? size : 9);
  el('problem-list').value = '';
  fillForm(); renderAll();
  hint('已新建空白题。先用局面工具摆子，再选择“解答落子”录入变化。', 'ok');
};
el('problem-list').onchange = () => {
  const id = el('problem-list').value;
  if(id) loadProblem(id);
  else {
    state = newState(Number(el('e-size').value) || 9);
    fillForm(); renderAll();
  }
};
el('delete-btn').onclick = async () => {
  if(!state.id){ toast('新题尚未保存，无需删除', 'bad'); return; }
  if(state.loadedKind === 'builtin' && !state.overridden){
    toast('这是内置题，不能直接删除；保存一次后可删除覆盖版本', 'bad'); return;
  }
  const msg = state.overridden ? '删除自定义覆盖并恢复内置原题？' : '永久删除这道自定义题？';
  if(!confirm(msg)) return;
  const d = await post('/api/study/problems/delete', {id: state.id});
  if(d.error){ toast('删除失败：' + d.error, 'bad'); return; }
  const id = state.id;
  await loadList();
  if(d.restored_builtin) await loadProblem(id);
  else { state = newState(9); el('problem-list').value = ''; fillForm(); renderAll(); }
  toast(d.restored_builtin ? '已恢复内置原题' : '题目已删除', 'ok');
};

document.addEventListener('keydown', ev => {
  if((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's'){
    ev.preventDefault(); saveProblem();
  }
});

async function init(){
  await loadList();
  const id = new URLSearchParams(location.search).get('id');
  if(id && problems.some(p => p.id === id)) await loadProblem(id);
  else { fillForm(); renderAll(); }
}
init();
