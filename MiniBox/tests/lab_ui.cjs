// Node.js 仅用于视图逻辑回归。内存中的合成样本只测试解析器，禁止当实测数据使用。
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const html=fs.readFileSync(__dirname+"/../web/lab.html","utf8");
const elements={};
function el(id){return elements[id]??={classList:{toggle(){}},setAttribute(){},value:25}}
const buttons=[el('tab0'),el('tab1'),el('tab2')];
const document={getElementById:el,querySelectorAll:()=>buttons};
const ctx=vm.createContext({document});
const run=s=>vm.runInContext(s,ctx);
run(html.split('<script>')[1].split('</script>')[0]);
assert.match(el('view').innerHTML,/3 \/ 3 通过/);
el("pre").onclick();
assert.doesNotMatch(el("view").innerHTML,/已变化/);
el("post").onclick();el("toggle").onclick();
assert.match(el("view").innerHTML,/[a-f0-9]{64}/);
buttons[1].onclick();
el("range").value=75;el("range").oninput();
assert.match(el("cmd").textContent,/75000 100000/);
buttons[2].onclick();
assert.match(el("view").innerHTML,/未测/);
assert.throws(()=>run("validate({})"));
run(`const fixture=JSON.parse(JSON.stringify(embedded));
fixture.os="Linux";
fixture.trials=[.25,.75].map(q=>({name:"lab-000000000000",pid:1234,member:true,quota:q,
limits:[q*100000+" 100000","67108864","16"],mean:q,elapsed:2,throttle:200,
raw:[[0,0,0,0,1],[1e9,q*1e6,100,0,1],[2e9,q*2e6,200,0,1]],
ns:Object.fromEntries(names.map(k=>[k,[k+":[1]",k+":[2]"]]))}));
data=validate(fixture);draw();`);
assert.match(el("badge").textContent,/5 \/ 5/);
buttons[1].onclick();
assert.match(el("view").innerHTML,/polyline/);
assert.match(el("view").innerHTML,/0.750 核/);
assert.throws(()=>run('fixture.trials[0].mean=2;validate(fixture)'));
el("reset").onclick();
assert.match(el("view").innerHTML,/3 \/ 3 通过/);
console.log("OK: file states, full hashes, quota control, namespace, report checks, plots, reset");
