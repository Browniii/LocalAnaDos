"""
Full Sandbox Admin UI & API for LocalAnaDos (http://127.0.0.1:10035/admin).
Provides one-click sandbox presets, live economy/profile editing, unit/weapon/item catalog
search & grant, custom gacha rate sliders, live traffic inspector, and save export/backup/reset.
"""
import os
from collections import deque
from typing import Any, Dict, Optional

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, JSONResponse

from .config import save_config
from .state import MasterDataCache, SaveManager

ADMIN_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>LocalAnaDos — Sandbox Admin UI</title>
<style>
  :root { color-scheme: dark; --bg:#0d1017; --card:#151924; --card2:#1a1f2e; --border:#262d40; --accent:#6c8cff; --ok:#3ad29f; --warn:#f5b942; --danger:#f26464; --text:#eaf0fb; --muted:#95a0b8; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--text); padding:20px; max-width:1120px; margin-inline:auto; }
  header { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:18px; }
  h1 { margin:0; font-size:22px; display:flex; align-items:center; gap:10px; }
  .pill { font-size:12px; padding:3px 9px; border-radius:999px; background:#1c2a24; color:var(--ok); border:1px solid #2b4a3d; font-weight:600; }
  .tabs { display:flex; gap:6px; border-bottom:1px solid var(--border); margin-bottom:18px; flex-wrap:wrap; }
  .tab { background:none; border:none; color:var(--muted); padding:10px 16px; cursor:pointer; font-weight:600; font-size:14px; border-bottom:2px solid transparent; }
  .tab.active { color:var(--accent); border-bottom-color:var(--accent); }
  .panel { display:none; }
  .panel.active { display:block; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(310px,1fr)); gap:16px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; }
  .card h2 { margin:0 0 12px; font-size:15px; color:#cdd7f4; }
  .stat { display:flex; justify-content:space-between; padding:6px 0; border-bottom:1px solid #1f2433; font-size:13.5px; }
  .stat:last-child { border-bottom:none; }
  .btn { display:inline-flex; align-items:center; gap:6px; border:none; border-radius:8px; padding:8px 13px; font-weight:600; font-size:13px; cursor:pointer; background:var(--accent); color:#0b0d13; margin:4px 4px 4px 0; }
  .btn:hover { filter:brightness(1.12); }
  .btn-ok { background:var(--ok); }
  .btn-warn { background:var(--warn); }
  .btn-danger { background:var(--danger); color:#fff; }
  .btn-ghost { background:var(--card2); color:var(--text); border:1px solid var(--border); }
  .row { display:flex; gap:10px; align-items:center; margin:8px 0; flex-wrap:wrap; }
  input[type="number"], input[type="text"], select { background:#0c0e14; border:1px solid var(--border); color:var(--text); padding:7px 10px; border-radius:7px; font-size:13px; }
  input[type="number"] { width:130px; }
  input[type="range"] { width:180px; accent-color:var(--accent); }
  label { font-size:13px; color:var(--muted); }
  table { width:100%; border-collapse:collapse; font-size:13px; margin-top:10px; }
  th, td { text-align:left; padding:7px 8px; border-bottom:1px solid #1f2535; }
  th { color:var(--muted); font-weight:600; }
  .mono { font-family:ui-monospace,Consolas,monospace; font-size:12.5px; }
  .badge-unhandled { color:var(--warn); font-weight:700; }
  #toast { position:fixed; bottom:18px; right:18px; max-width:420px; padding:12px 15px; border-radius:10px; background:#192136; border:1px solid var(--accent); display:none; font-size:12.5px; white-space:pre-wrap; box-shadow:0 8px 24px rgba(0,0,0,.45); z-index:99; }
</style>
</head>
<body>
  <header>
    <h1>LocalAnaDos Sandbox <span class="pill">LIVE</span></h1>
    <div>
      <button class="btn btn-ghost" onclick="refreshAll()">Refresh</button>
      <a class="btn btn-ghost" href="/admin/api/export_save" download="LocalAnaDos_save.json" style="text-decoration:none">Export save.json</a>
    </div>
  </header>

  <div class="tabs">
    <button class="tab active" onclick="showTab('dashboard', this)">Dashboard &amp; Unlocks</button>
    <button class="tab" onclick="showTab('catalog', this)">Catalog &amp; Grant</button>
    <button class="tab" onclick="showTab('economy', this)">Economy &amp; Profile</button>
    <button class="tab" onclick="showTab('sandbox', this)">Sandbox Rules</button>
    <button class="tab" onclick="showTab('traffic', this)">Live Traffic</button>
  </div>

  <!-- DASHBOARD -->
  <div id="tab-dashboard" class="panel active">
    <div class="grid">
      <div class="card">
        <h2>Player &amp; Save Summary</h2>
        <div id="stats">Loading...</div>
      </div>
      <div class="card">
        <h2>One-Click Sandbox Unlocks</h2>
        <p style="font-size:12.5px;color:var(--muted);margin-top:0">Masterdata caches automatically on your first game boot. After that, every unlock button works offline.</p>
        <button class="btn btn-ok" onclick="post('/admin/api/unlock_everything')">Unlock &amp; Max Everything</button>
        <button class="btn btn-warn" onclick="post('/admin/api/max_owned')">Max All Owned Units &amp; Weapons</button><br/>
        <button class="btn" onclick="post('/admin/api/unlock_units', {maxed:true})">All Units (Maxed)</button>
        <button class="btn btn-ghost" onclick="post('/admin/api/unlock_units', {maxed:false})">All Units (Lv 1)</button>
        <button class="btn" onclick="post('/admin/api/unlock_equipments', {maxed:true})">All Weapons (Maxed)</button>
        <button class="btn" onclick="post('/admin/api/unlock_items', {qty:9999})">All Items x9999</button>
        <button class="btn" onclick="post('/admin/api/unlock_gallery')">All EX Stills &amp; Gallery CGs</button>
        <button class="btn" onclick="post('/admin/api/unlock_quests')">Clear All Quests</button>
      </div>
    </div>
  </div>

  <!-- CATALOG & GRANT -->
  <div id="tab-catalog" class="panel">
    <div class="card">
      <h2>Quick Grant by ID</h2>
      <div class="row">
        <label>Unit ID:</label><input id="g_unit_id" type="number" value="1" />
        <label><input id="g_unit_max" type="checkbox" checked /> Maxed</label>
        <button class="btn btn-ok" onclick="grantUnit()">Grant Unit</button>
      </div>
      <div class="row">
        <label>Weapon ID:</label><input id="g_eq_id" type="number" value="1" />
        <label><input id="g_eq_max" type="checkbox" checked /> Maxed</label>
        <button class="btn" onclick="grantEq()">Grant Weapon</button>
      </div>
      <div class="row">
        <label>Item ID:</label><input id="g_item_id" type="number" value="20000" />
        <label>Qty:</label><input id="g_item_qty" type="number" value="1000" />
        <button class="btn" onclick="grantItem()">Add Item</button>
      </div>
    </div>

    <div class="card" style="margin-top:16px">
      <h2>MasterData Catalog Browser</h2>
      <div class="row">
        <select id="cat_kind" onchange="loadCatalog()">
          <option value="units">Units (master_units)</option>
          <option value="equipments">Weapons (master_equipments)</option>
          <option value="items">Items (master_items)</option>
          <option value="chapters">Quests (master_chapters)</option>
        </select>
        <input id="cat_q" type="text" placeholder="Filter by ID or rarity..." oninput="loadCatalog()" style="width:220px" />
        <span id="cat_info" style="font-size:12.5px;color:var(--muted)"></span>
      </div>
      <div style="max-height:360px;overflow:auto">
        <table>
          <thead><tr><th>ID</th><th>Details</th><th>Action</th></tr></thead>
          <tbody id="cat_body"></tbody>
        </table>
      </div>
    </div>
  </div>

  <!-- ECONOMY & PROFILE -->
  <div id="tab-economy" class="panel">
    <div class="grid">
      <div class="card">
        <h2>Currency &amp; Stamina</h2>
        <div class="row"><label style="width:110px">Free DVS:</label><input id="e_dvs" type="number" /></div>
        <div class="row"><label style="width:110px">Paid DVS:</label><input id="e_dvs_pay" type="number" /></div>
        <div class="row"><label style="width:110px">Gold (Doller):</label><input id="e_doller" type="number" /></div>
        <div class="row"><label style="width:110px">Stamina:</label><input id="e_stamina" type="number" /></div>
        <button class="btn btn-ok" onclick="saveEconomy()">Apply Economy</button>
        <button class="btn btn-ghost" onclick="post('/admin/api/currency', {dvs:999999, dvs_payment:999999, doller:99999999, stamina:999})">Max All Currency</button>
      </div>
      <div class="card">
        <h2>Player Profile</h2>
        <div class="row"><label style="width:110px">Player Name:</label><input id="p_name" type="text" style="width:180px" /></div>
        <div class="row"><label style="width:110px">Hero Name:</label><input id="p_hero" type="text" style="width:180px" /></div>
        <div class="row"><label style="width:110px">Player Level:</label><input id="p_level" type="number" /></div>
        <div class="row"><label style="width:110px">Comment:</label><input id="p_comment" type="text" style="width:220px" /></div>
        <button class="btn" onclick="saveProfile()">Save Profile</button>
      </div>
    </div>
  </div>

  <!-- SANDBOX RULES -->
  <div id="tab-sandbox" class="panel">
    <div class="grid">
      <div class="card">
        <h2>Sandbox &amp; Gacha Rules</h2>
        <div class="row"><label><input id="cfg_auto_ui" type="checkbox" /> Auto-open Admin UI on One-Click Launch</label></div>
        <div class="row"><label><input id="cfg_unlock" type="checkbox" /> Auto Unlock-All on First MasterData Load</label></div>
        <div class="row"><label><input id="cfg_gacha" type="checkbox" /> Free Gacha Pulls (don't deduct DVS/Tickets)</label></div>
        <div class="row"><label><input id="cfg_stamina" type="checkbox" /> Infinite Stamina (999)</label></div>
        <div class="row">
          <label>High-Rarity Rate Boost:</label>
          <input id="cfg_ssr" type="range" min="0" max="100" step="5" oninput="document.getElementById('ssr_val').textContent=this.value+'%'" />
          <b id="ssr_val">25%</b>
        </div>
        <button class="btn btn-warn" onclick="saveCfg()">Save Sandbox Settings</button>
      </div>
      <div class="card">
        <h2>Save Backup &amp; Reset</h2>
        <p style="font-size:13px;color:var(--muted);margin-top:0">Local save lives at <code>data/save.json</code>. Resets automatically create a backup first.</p>
        <button class="btn" onclick="post('/admin/api/backup')">Create Backup Now</button>
        <button class="btn btn-danger" onclick="if(confirm('Reset save to fresh starter? A backup will be saved first.')) post('/admin/api/reset')">Reset Save to Starter</button>
      </div>
    </div>
  </div>

  <!-- LIVE TRAFFIC -->
  <div id="tab-traffic" class="panel">
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <h2 style="margin:0">Recent Game API Traffic</h2>
        <button class="btn btn-ghost" onclick="loadTraffic()">Refresh Logs</button>
      </div>
      <div style="max-height:420px;overflow:auto;margin-top:8px">
        <table>
          <thead><tr><th>Time (UTC)</th><th>Method</th><th>Path</th><th>Status</th></tr></thead>
          <tbody id="traffic_body" class="mono"></tbody>
        </table>
      </div>
    </div>
  </div>

  <div id="toast"></div>

<script>
function showTab(name, btn) {
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  btn.classList.add('active');
  if (name === 'catalog') loadCatalog();
  if (name === 'traffic') loadTraffic();
}

function toast(msg) {
  const t = document.getElementById('toast');
  t.textContent = typeof msg === 'string' ? msg : JSON.stringify(msg, null, 2);
  t.style.display = 'block';
  clearTimeout(window._toastT);
  window._toastT = setTimeout(() => t.style.display = 'none', 4500);
}

async function post(url, body={}) {
  const r = await fetch(url, { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
  const d = await r.json();
  toast(d);
  refreshAll();
}

async function refreshAll() {
  const r = await fetch('/admin/api/status');
  const d = await r.json();
  const p = d.player;
  document.getElementById('stats').innerHTML = [
    ['Player', `${p.name} (Lv.${p.level})`],
    ['UUID', p.uuid],
    ['DVS (Free / Paid)', `${p.dvs.toLocaleString()} / ${p.dvs_payment.toLocaleString()}`],
    ['Gold (Doller)', p.doller.toLocaleString()],
    ['Stamina', p.stamina],
    ['Units Owned', d.counts.units],
    ['Weapons Owned', d.counts.equipments],
    ['Items Owned', d.counts.items],
    ['Quests Cleared', d.counts.quests],
    ['EX Stills / Gallery', `${d.counts.exstills} / ${d.counts.galleries}`],
    ['Cached Master Tables', Object.keys(d.master_summary).length],
  ].map(([k,v]) => `<div class="stat"><span>${k}</span><b>${v}</b></div>`).join('');

  document.getElementById('e_dvs').value = p.dvs;
  document.getElementById('e_dvs_pay').value = p.dvs_payment;
  document.getElementById('e_doller').value = p.doller;
  document.getElementById('e_stamina').value = p.stamina;
  document.getElementById('p_name').value = p.name;
  document.getElementById('p_hero').value = p.hero_name;
  document.getElementById('p_level').value = p.level;
  document.getElementById('p_comment').value = p.players_comment || '';

  document.getElementById('cfg_auto_ui').checked = d.sandbox.auto_open_admin_ui !== false;
  document.getElementById('cfg_unlock').checked = !!d.sandbox.unlock_all_on_master_load;
  document.getElementById('cfg_gacha').checked = d.sandbox.free_gacha !== false;
  document.getElementById('cfg_stamina').checked = d.sandbox.free_stamina !== false;
  const pct = Math.round((d.sandbox.ssr_rate_boost ?? 0.25) * 100);
  document.getElementById('cfg_ssr').value = pct;
  document.getElementById('ssr_val').textContent = pct + '%';
}

function grantUnit() { post('/admin/api/grant_unit', { unit_id: +document.getElementById('g_unit_id').value, maxed: document.getElementById('g_unit_max').checked }); }
function grantEq() { post('/admin/api/grant_equipment', { equipment_id: +document.getElementById('g_eq_id').value, maxed: document.getElementById('g_eq_max').checked }); }
function grantItem() { post('/admin/api/grant_item', { item_id: +document.getElementById('g_item_id').value, qty: +document.getElementById('g_item_qty').value }); }

function saveEconomy() {
  post('/admin/api/currency', {
    dvs: +document.getElementById('e_dvs').value,
    dvs_payment: +document.getElementById('e_dvs_pay').value,
    doller: +document.getElementById('e_doller').value,
    stamina: +document.getElementById('e_stamina').value,
  });
}

function saveProfile() {
  post('/admin/api/profile', {
    name: document.getElementById('p_name').value,
    hero_name: document.getElementById('p_hero').value,
    level: +document.getElementById('p_level').value,
    players_comment: document.getElementById('p_comment').value,
  });
}

function saveCfg() {
  post('/admin/api/config', {
    auto_open_admin_ui: document.getElementById('cfg_auto_ui').checked,
    unlock_all_on_master_load: document.getElementById('cfg_unlock').checked,
    free_gacha: document.getElementById('cfg_gacha').checked,
    free_stamina: document.getElementById('cfg_stamina').checked,
    ssr_rate_boost: (+document.getElementById('cfg_ssr').value) / 100,
  });
}

async function loadCatalog() {
  const kind = document.getElementById('cat_kind').value;
  const q = encodeURIComponent(document.getElementById('cat_q').value.trim());
  const r = await fetch(`/admin/api/catalog?kind=${kind}&q=${q}`);
  const d = await r.json();
  document.getElementById('cat_info').textContent = `Showing ${d.items.length} of ${d.total}`;
  const tb = document.getElementById('cat_body');
  if (!d.items.length) {
    tb.innerHTML = '<tr><td colspan="3" style="color:var(--muted)">No entries cached yet — launch the game once to cache official masterdata.</td></tr>';
    return;
  }
  tb.innerHTML = d.items.map(it => {
    let act = '';
    if (kind === 'units') act = `<button class="btn btn-ok" style="padding:4px 9px" onclick="post('/admin/api/grant_unit',{unit_id:${it.id},maxed:true})">Grant Max</button>`;
    else if (kind === 'equipments') act = `<button class="btn" style="padding:4px 9px" onclick="post('/admin/api/grant_equipment',{equipment_id:${it.id},maxed:true})">Grant Max</button>`;
    else if (kind === 'items') act = `<button class="btn" style="padding:4px 9px" onclick="post('/admin/api/grant_item',{item_id:${it.id},qty:100})">+100</button>`;
    else act = `<span style="color:var(--muted)">Chapter</span>`;
    return `<tr><td class="mono">${it.id}</td><td>${it.summary}</td><td>${act}</td></tr>`;
  }).join('');
}

async function loadTraffic() {
  const r = await fetch('/admin/api/traffic');
  const d = await r.json();
  const tb = document.getElementById('traffic_body');
  if (!d.logs.length) {
    tb.innerHTML = '<tr><td colspan="4" style="color:var(--muted)">No game traffic recorded yet.</td></tr>';
    return;
  }
  tb.innerHTML = d.logs.map(l => {
    const cls = l.method.startsWith('UNHANDLED') ? ' class="badge-unhandled"' : '';
    return `<tr><td>${l.time}</td><td${cls}>${l.method}</td><td>${l.path}</td><td>${l.status}</td></tr>`;
  }).join('');
}

refreshAll();
</script>
</body>
</html>
"""


def build_admin_router(
    cfg: Dict[str, Any],
    master: MasterDataCache,
    save: SaveManager,
    recent_logs: Optional[deque] = None,
) -> APIRouter:
    r = APIRouter()
    logs_ref = recent_logs if recent_logs is not None else deque(maxlen=150)

    @r.get("/admin", response_class=HTMLResponse)
    @r.get("/", response_class=HTMLResponse)
    async def admin_page():
        gm = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "gm.html")
        if os.path.isfile(gm):
            return HTMLResponse(open(gm, encoding="utf-8").read(), headers={"Cache-Control": "no-store"})
        return HTMLResponse(ADMIN_HTML)

    @r.get("/admin/classic", response_class=HTMLResponse)
    async def admin_page_classic():
        return HTMLResponse(ADMIN_HTML)

    @r.get("/admin/api/status")
    async def admin_status():
        return {
            "ok": True,
            "player": save.get_player(),
            "counts": {
                "units": len(save.data.get("units", {})),
                "equipments": len(save.data.get("equipments", {})),
                "items": len(save.data.get("items", {})),
                "quests": len(save.data.get("quests", {})),
                "exstills": len(save.data.get("unit_exstills", [])),
                "galleries": len(save.data.get("galleries", [])),
            },
            "master_summary": master.summary(),
            "sandbox": cfg.get("sandbox", {}),
        }

    @r.get("/admin/api/catalog")
    async def admin_catalog(kind: str = "units", q: str = "", limit: int = 80):
        table_map = {
            "units": "master_units",
            "equipments": "master_equipments",
            "items": "master_items",
            "chapters": "master_chapters",
        }
        rows = master.get_table(table_map.get(kind, "master_units"))
        ql = q.strip().lower()
        out = []
        for row in rows:
            rid = row.get("id")
            if rid is None:
                continue
            if kind == "units":
                summary = f"Rarity {row.get('rarity','?')} | Class {row.get('class_id','?')} | Group {row.get('group_id','?')}"
            elif kind == "equipments":
                summary = f"Rarity {row.get('rarity','?')} | MaxLv {row.get('max_equipment_level','?')} | Group {row.get('group_id','?')}"
            elif kind == "items":
                summary = f"Rarity {row.get('rarity','?')} | Cat {row.get('major_category','?')}/{row.get('middle_category','?')}"
            else:
                summary = f"Story {row.get('story_id','?')} | Field {row.get('field_id','?')} | Stamina {row.get('stamina','?')}"
            if ql and ql not in str(rid).lower() and ql not in summary.lower():
                continue
            out.append({"id": int(rid), "summary": summary})
            if len(out) >= limit:
                break
        return {"ok": True, "total": len(rows), "items": out}

    @r.get("/admin/api/traffic")
    async def admin_traffic():
        return {"ok": True, "logs": list(logs_ref)}

    @r.get("/admin/api/export_save")
    async def admin_export_save():
        with save.lock:
            return JSONResponse(content=save.data)

    @r.post("/admin/api/unlock_everything")
    async def admin_unlock_everything():
        return {"ok": True, "result": save.unlock_everything(maxed=True)}

    @r.post("/admin/api/max_owned")
    async def admin_max_owned():
        return {"ok": True, "result": save.max_all_owned()}

    @r.post("/admin/api/unlock_units")
    async def admin_unlock_units(payload: Dict[str, Any] = None):
        maxed = bool((payload or {}).get("maxed", True))
        return {"ok": True, "units": save.unlock_all_units(maxed=maxed)}

    @r.post("/admin/api/unlock_equipments")
    async def admin_unlock_equipments(payload: Dict[str, Any] = None):
        maxed = bool((payload or {}).get("maxed", True))
        return {"ok": True, "equipments_added": save.unlock_all_equipments(maxed=maxed)}

    @r.post("/admin/api/unlock_items")
    async def admin_unlock_items(payload: Dict[str, Any] = None):
        qty = int((payload or {}).get("qty", 9999))
        return {"ok": True, "items": save.unlock_all_items(qty=qty)}

    @r.post("/admin/api/unlock_gallery")
    async def admin_unlock_gallery():
        return {"ok": True, "result": save.unlock_all_stills_and_gallery()}

    @r.post("/admin/api/unlock_quests")
    async def admin_unlock_quests():
        return {"ok": True, "quests_added": save.unlock_all_quests()}

    @r.post("/admin/api/currency")
    async def admin_currency(payload: Dict[str, Any]):
        with save.lock:
            p = save.data["player"]
            for k in ("dvs", "dvs_payment", "doller", "stamina"):
                if k in payload:
                    p[k] = int(payload[k])
            save.save()
        return {"ok": True, "player": save.get_player()}

    @r.post("/admin/api/profile")
    async def admin_profile(payload: Dict[str, Any]):
        with save.lock:
            p = save.data["player"]
            for k in ("name", "hero_name", "players_comment"):
                if k in payload:
                    p[k] = str(payload[k])
            if "level" in payload:
                p["level"] = max(1, int(payload["level"]))
            save.save()
        return {"ok": True, "player": save.get_player()}

    @r.post("/admin/api/grant_unit")
    async def admin_grant_unit(payload: Dict[str, Any]):
        uid = int(payload.get("unit_id", 1))
        maxed = bool(payload.get("maxed", True))
        if not save.master.is_unit_available(uid):
            return {"ok": False, "error": f"Unit {uid} has no art in the client's Addressables catalog; granting it would crash the game."}
        u, is_new = save.grant_unit(uid, maxed=maxed)
        return {"ok": True, "is_new": is_new, "unit": u}

    @r.post("/admin/api/grant_equipment")
    async def admin_grant_equipment(payload: Dict[str, Any]):
        eid = int(payload.get("equipment_id", 1))
        maxed = bool(payload.get("maxed", True))
        eq = save.grant_equipment(eid, maxed=maxed)
        return {"ok": True, "equipment": eq}

    @r.post("/admin/api/grant_item")
    async def admin_grant_item(payload: Dict[str, Any]):
        iid = int(payload.get("item_id", 20000))
        qty = int(payload.get("qty", 100))
        it = save.add_item(iid, qty)
        return {"ok": True, "item": it}

    @r.post("/admin/api/config")
    async def admin_config(payload: Dict[str, Any]):
        sb = cfg.setdefault("sandbox", {})
        for k in ("auto_open_admin_ui", "unlock_all_on_master_load", "free_stamina", "free_gacha", "ssr_rate_boost"):
            if k in payload:
                sb[k] = payload[k]
        save_config(cfg)
        return {"ok": True, "sandbox": sb}

    @r.post("/admin/api/backup")
    async def admin_backup():
        path = save.backup("manual")
        return {"ok": True, "backup_path": path}

    @r.post("/admin/api/reset")
    async def admin_reset():
        path = save.reset_save()
        return {"ok": True, "backup_before_reset": path}

    return r
