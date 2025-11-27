const express = require('express');
const fetch = require('node-fetch');

const app = express();
const PORT = process.env.PORT || 3000;

let config = {
    webhook: process.env.DISCORD_WEBHOOK || '',
    threshold: parseFloat(process.env.VIX_THRESHOLD) || 20
};

let state = { vix: null, change: null, mode: null, lastMode: null, lastUpdate: null, source: null, error: null };

app.use(express.json());

async function fetchVix() {
    console.log('[' + new Date().toLocaleTimeString() + '] Fetching VIX...');
    
    try {
        const response = await fetch('https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?interval=1d&range=2d', {
            headers: { 'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36' }
        });
        if (response.ok) {
            const data = await response.json();
            if (data.chart?.result?.[0]) {
                const r = data.chart.result[0];
                const vix = r.meta.regularMarketPrice;
                const prev = r.meta.chartPreviousClose || r.meta.previousClose;
                if (vix > 0) { processVix(vix, vix - (prev || vix), 'Yahoo'); return; }
            }
        }
    } catch (e) { console.log('Yahoo failed:', e.message); }
    
    try {
        const response = await fetch('https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols=.VIX&requestMethod=itv&partnerId=2&exthrs=1&output=json');
        if (response.ok) {
            const data = await response.json();
            if (data.FormattedQuoteResult?.FormattedQuote?.[0]) {
                const q = data.FormattedQuoteResult.FormattedQuote[0];
                const vix = parseFloat(q.last);
                if (vix > 0) { processVix(vix, parseFloat(q.change) || 0, 'CNBC'); return; }
            }
        }
    } catch (e) { console.log('CNBC failed:', e.message); }
    
    state.error = 'Data sources unavailable';
}

function processVix(vix, change, source) {
    state.vix = vix; state.change = change; state.source = source;
    state.lastUpdate = new Date().toISOString(); state.error = null;
    
    const newMode = vix < config.threshold ? 'AGGRESSIVE' : 'CONSERVATIVE';
    if (state.lastMode && state.lastMode !== newMode) {
        console.log('*** MODE CHANGE:', state.lastMode, '->', newMode, '***');
        sendDiscordAlert(vix, newMode);
    }
    state.lastMode = state.mode; state.mode = newMode;
    console.log('VIX:', vix.toFixed(2), '(' + source + ') | Mode:', newMode);
}

async function sendDiscordAlert(vix, mode) {
    if (!config.webhook) return;
    const color = mode === 'AGGRESSIVE' ? 16744448 : 65280;
    const emoji = mode === 'AGGRESSIVE' ? '🔥' : '🛡️';
    
    try {
        await fetch(config.webhook, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                username: 'RQ LABS VIX Monitor',
                content: '||@everyone|| **Mode Change!**',
                embeds: [{
                    title: emoji + ' SWITCH TO: ' + mode,
                    description: mode === 'AGGRESSIVE' ? '**VIX dropped** - Use Aggressive mode' : '**VIX elevated** - Use Conservative mode',
                    color: color,
                    fields: [
                        { name: '📊 VIX', value: vix.toFixed(2), inline: true },
                        { name: '🎯 Threshold', value: config.threshold.toString(), inline: true }
                    ],
                    footer: { text: 'RQ LABS - PD Range 72' },
                    timestamp: new Date().toISOString()
                }]
            })
        });
        console.log('Discord alert sent!');
    } catch (e) { console.error('Discord error:', e.message); }
}

async function testWebhook() {
    if (!config.webhook) return { success: false, error: 'No webhook' };
    try {
        const res = await fetch(config.webhook, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                username: 'RQ LABS VIX Monitor',
                embeds: [{
                    title: '✅ Connected!',
                    description: 'VIX Monitor running 24/7',
                    color: 65280,
                    fields: [
                        { name: 'VIX', value: state.vix?.toFixed(2) || '--', inline: true },
                        { name: 'Mode', value: state.mode || '--', inline: true }
                    ],
                    timestamp: new Date().toISOString()
                }]
            })
        });
        return { success: res.ok || res.status === 204 };
    } catch (e) { return { success: false, error: e.message }; }
}

app.get('/api/vix', (req, res) => res.json({ ...state, threshold: config.threshold }));
app.get('/api/refresh', async (req, res) => { await fetchVix(); res.json(state); });
app.post('/api/config', (req, res) => {
    if (req.body.webhook) config.webhook = req.body.webhook;
    if (req.body.threshold) config.threshold = parseFloat(req.body.threshold);
    if (state.vix) state.mode = state.vix < config.threshold ? 'AGGRESSIVE' : 'CONSERVATIVE';
    res.json({ success: true });
});
app.post('/api/test', async (req, res) => res.json(await testWebhook()));
app.get('/health', (req, res) => res.json({ status: 'ok' }));

app.get('/', (req, res) => {
    res.send(`<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>RQ LABS VIX</title>
<style>*{margin:0;padding:0;box-sizing:border-box}body{font-family:-apple-system,sans-serif;background:#0a0a0f;color:#fff;min-height:100vh;padding:20px}.c{max-width:500px;margin:0 auto}h1{text-align:center;font-size:28px;background:linear-gradient(90deg,#00ff88,#00d4ff);-webkit-background-clip:text;-webkit-text-fill-color:transparent}.sub{text-align:center;color:#666;font-size:12px;margin-bottom:30px}.card{background:#111;border:1px solid #222;border-radius:12px;padding:25px;margin-bottom:15px;text-align:center}.vix{font-size:72px;font-weight:700}.src{font-size:11px;color:#444;margin-top:5px}.change{font-size:16px;margin-top:5px}.up{color:#ff4444}.down{color:#00ff88}.mode{display:inline-block;padding:12px 35px;border-radius:50px;font-size:22px;font-weight:700;margin:10px 0}.aggressive{background:linear-gradient(90deg,#ff6b35,#f7931e);color:#000}.conservative{background:linear-gradient(90deg,#00ff88,#00d4ff);color:#000}.desc{color:#888;font-size:13px}label{color:#888;font-size:13px;display:block;text-align:left;margin-top:15px}input{background:#1a1a1f;border:1px solid #333;border-radius:8px;padding:12px;color:#fff;width:100%;margin:8px 0;font-size:14px}input:focus{outline:none;border-color:#00ff88}.btn{width:100%;padding:14px;border:none;border-radius:8px;font-size:15px;font-weight:600;cursor:pointer;margin-top:10px}.p{background:linear-gradient(90deg,#00ff88,#00d4ff);color:#000}.s{background:#222;color:#fff}.btn:hover{opacity:0.9}.status{padding:12px;border-radius:8px;margin-top:12px;font-size:13px;display:none}.ok{background:rgba(0,255,136,0.1);color:#00ff88;display:block}.err{background:rgba(255,68,68,0.1);color:#ff4444;display:block}.live{width:8px;height:8px;background:#00ff88;border-radius:50%;display:inline-block;margin-right:8px;animation:p 2s infinite}@keyframes p{0%,100%{opacity:1}50%{opacity:.3}}.foot{text-align:center;color:#444;font-size:11px;margin-top:20px}</style></head>
<body><div class="c"><h1>RQ LABS</h1><p class="sub">VIX Monitor • 24/7 Cloud</p>
<div class="card" id="vc"><div><span class="live"></span>CBOE VIX</div><div class="vix" id="vv">--</div><div class="change" id="ch">Loading...</div><div class="src" id="src"></div></div>
<div class="card"><div class="mode conservative" id="mb">LOADING</div><div class="desc" id="md">Fetching...</div></div>
<div class="card" style="text-align:left"><label>VIX Threshold</label><input type="number" id="th" value="20"><label>Discord Webhook</label><input type="text" id="wh" placeholder="https://discord.com/api/webhooks/..."><button class="btn p" onclick="save()">💾 Save</button><button class="btn s" onclick="test()">🔔 Test</button><div class="status" id="st"></div></div>
<div class="foot">Updates every 60s • <span id="lu">--</span></div></div>
<script>
async function load(){try{const r=await fetch('/api/vix'),d=await r.json();if(d.vix){document.getElementById('vv').textContent=d.vix.toFixed(2);if(d.change!=null)document.getElementById('ch').innerHTML='<span class="'+(d.change>=0?'up':'down')+'">'+(d.change>=0?'+':'')+d.change.toFixed(2)+'</span>';document.getElementById('vc').style.borderColor=d.vix<20?'#00ff88':d.vix<25?'#f7931e':'#ff4444';if(d.source)document.getElementById('src').textContent='via '+d.source;}if(d.mode){const m=document.getElementById('mb');m.textContent=d.mode;m.className='mode '+d.mode.toLowerCase();document.getElementById('md').textContent=d.mode==='AGGRESSIVE'?'🔥 More signals':'🛡️ Fewer signals';}if(d.threshold)document.getElementById('th').value=d.threshold;if(d.lastUpdate)document.getElementById('lu').textContent=new Date(d.lastUpdate).toLocaleTimeString();if(d.error)document.getElementById('ch').textContent=d.error;}catch(e){}}
async function save(){await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({webhook:document.getElementById('wh').value,threshold:document.getElementById('th').value})});localStorage.setItem('wh',document.getElementById('wh').value);show('Saved!','ok');load();}
async function test(){const w=document.getElementById('wh').value;if(!w){show('Enter webhook','err');return;}await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({webhook:w})});localStorage.setItem('wh',w);const r=await fetch('/api/test',{method:'POST'}),d=await r.json();show(d.success?'✓ Check Discord!':'✗ '+d.error,d.success?'ok':'err');}
function show(m,t){const s=document.getElementById('st');s.textContent=m;s.className='status '+t;setTimeout(()=>s.className='status',4000);}
const sw=localStorage.getItem('wh');if(sw)document.getElementById('wh').value=sw;load();setInterval(load,60000);
</script></body></html>`);
});

app.listen(PORT, () => {
    console.log('\\n=== RQ LABS VIX MONITOR ===');
    console.log('Port:', PORT);
    console.log('Webhook:', config.webhook ? 'Set via env' : 'Not set');
    console.log('===========================\\n');
    fetchVix();
    setInterval(fetchVix, 60000);
});
