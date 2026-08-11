import * as pdfjsLib from "/static/vendor/pdfjs/pdf.mjs";
import { EventBus, PDFLinkService, PDFViewer } from "/static/vendor/pdfjs/pdf_viewer.mjs";

pdfjsLib.GlobalWorkerOptions.workerSrc = "/static/vendor/pdfjs/pdf.worker.mjs";
const $ = id => document.getElementById(id);
let papers = [], selected = new Set(), activePaper = null, currentPage = 1;
let pdfDocument = null, pdfViewer = null, eventBus = null, linkService = null;
let conversation = [], sending = false, selectionSnapshot = null;
let annotations = [], resizeTimer = null;
const collapsedLibraries = new Set(JSON.parse(localStorage.getItem("paperRagCollapsedLibraries") || "[]"));
const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));
const paperLabel = p => p.title && p.title !== p.filename ? p.title : p.filename;

async function api(url, options={}) {
  const response = await fetch(url, options);
  const raw = await response.text();
  let body;
  try { body = raw ? JSON.parse(raw) : {}; } catch { body = {detail: raw || `HTTP ${response.status}`}; }
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail || body));
  return body;
}

function renderText(text) {
  let safe = escapeHtml(text);
  safe = safe.replace(/\[([^\]]+)\]\((\/pdf\/([a-f0-9]{16})(?:#page=\d+)?)\)/g, '<a href="$2" data-paper="$3">$1 →</a>');
  return safe.replace(/\n/g,"<br>");
}

function visiblePapers() {
  const query = $("paperSearch").value.trim().toLocaleLowerCase();
  return papers.filter(p => !query || `${p.filename} ${p.title||""} ${p.authors||""} ${p.doi||""} ${p.relative_path||""}`.toLocaleLowerCase().includes(query));
}

function updateScope() {
  const chosen = papers.filter(p => selected.has(p.paper_id));
  const label = chosen.length ? `已选 ${chosen.length} 篇论文` : "全部已索引论文";
  $("scopeValue").textContent = label; $("chatScope").textContent = label;
  $("scopeChips").innerHTML = chosen.length
    ? `<span class="scope-chip">范围：${chosen.length} 篇</span>` + chosen.map(p => `<span class="scope-chip" title="${escapeHtml(paperLabel(p))}">${escapeHtml(paperLabel(p))}</span>`).join("")
    : '<span class="scope-chip all">范围：全部论文</span>';
}

function renderTree() {
  const visible = visiblePapers(), groups = new Map();
  visible.forEach(p => { const key=p.library||"默认论文库"; if(!groups.has(key)) groups.set(key,[]); groups.get(key).push(p); });
  if (!visible.length) { $("paperTree").innerHTML='<div class="quiet">没有匹配的论文</div>'; return; }
  $("paperTree").innerHTML = [...groups].map(([name,items]) => {
    const allChecked=items.every(p=>selected.has(p.paper_id)), collapsed=collapsedLibraries.has(name);
    return `<section class="library ${collapsed?'collapsed':''}" data-library="${escapeHtml(name)}"><div class="library-name"><span class="caret">▾</span><input class="library-check" type="checkbox" ${allChecked?'checked':''} title="勾选该论文库"><span>${escapeHtml(name)}</span><span class="library-count">${items.length}</span></div><div class="paper-list">${items.map(p=>`<div class="paper ${activePaper?.paper_id===p.paper_id?'active':''}" data-id="${p.paper_id}" title="${escapeHtml(p.relative_path||p.filename)}"><input class="paper-check" type="checkbox" ${selected.has(p.paper_id)?'checked':''}><div class="paper-name">${escapeHtml(p.filename)}</div><div class="paper-title">${escapeHtml(p.title||"未识别标题")}</div></div>`).join("")}</div></section>`;
  }).join("");
  document.querySelectorAll(".library-name").forEach(header => header.addEventListener("click", event => {
    const section=header.closest(".library"), name=section.dataset.library;
    if (event.target.classList.contains("library-check")) {
      const ids=[...section.querySelectorAll(".paper")].map(row=>row.dataset.id);
      event.target.checked ? ids.forEach(id=>selected.add(id)) : ids.forEach(id=>selected.delete(id));
      updateScope(); renderTree(); return;
    }
    collapsedLibraries.has(name) ? collapsedLibraries.delete(name) : collapsedLibraries.add(name);
    localStorage.setItem("paperRagCollapsedLibraries",JSON.stringify([...collapsedLibraries])); renderTree();
  }));
  document.querySelectorAll(".paper").forEach(row => row.addEventListener("click", event => {
    const paper=papers.find(p=>p.paper_id===row.dataset.id); if(!paper)return;
    if(event.target.classList.contains("paper-check")){event.target.checked?selected.add(paper.paper_id):selected.delete(paper.paper_id);updateScope();renderTree();return;}
    openPaper(paper);
  }));
}

async function openPaper(paper) {
  activePaper=paper; currentPage=1; pdfDocument=null; pdfViewer=null; annotations=[]; renderTree();
  $("openZotero").classList.toggle("hidden",!paper.zotero_select_uri);
  $("readerTitle").textContent=paperLabel(paper); $("readerBody").innerHTML='<div class="empty-reader">正在打开 PDF…</div>';
  try {
    const task=pdfjsLib.getDocument({url:`/pdf/${paper.paper_id}`,cMapUrl:"/static/vendor/pdfjs/cmaps/",cMapPacked:true,standardFontDataUrl:"/static/vendor/pdfjs/standard_fonts/",wasmUrl:"/static/vendor/pdfjs/wasm/"});
    pdfDocument=await task.promise; $("pageTotal").textContent=`/ ${pdfDocument.numPages}`;
    annotations=(await api(`/api/annotations?paper_id=${paper.paper_id}`)).annotations;
    mountContinuousViewer(); activateMobile("readerPane");
  } catch(error) { $("readerBody").innerHTML=`<div class="empty-reader error-card">无法打开 PDF：${escapeHtml(error.message)}</div>`; }
}

function mountContinuousViewer() {
  const container=$("readerBody");
  container.replaceChildren(Object.assign(document.createElement("div"),{id:"pdfViewer",className:"pdfViewer"}));
  eventBus=new EventBus(); linkService=new PDFLinkService({eventBus});
  pdfViewer=new PDFViewer({container,viewer:$("pdfViewer"),eventBus,linkService,textLayerMode:1,annotationMode:0});
  linkService.setViewer(pdfViewer); linkService.setDocument(pdfDocument,null);
  eventBus.on("pagesinit",()=>{pdfViewer.currentScaleValue="page-width";navigatePage(1);});
  eventBus.on("pagechanging",({pageNumber})=>{currentPage=pageNumber;$("pageInput").value=pageNumber;});
  eventBus.on("pagerendered",({pageNumber})=>renderAnnotations(pageNumber));
  pdfViewer.setDocument(pdfDocument); selectionSnapshot=null; $("selectionBar").classList.add("hidden");
}

function navigatePage(pageNumber){
  if(!pdfViewer||!pdfDocument)return;
  currentPage=Math.min(pdfDocument.numPages,Math.max(1,Number(pageNumber)||1));
  pdfViewer.currentPageNumber=currentPage; $("pageInput").value=currentPage;
}

function renderAnnotations(pageNumber){
  const page=$("pdfViewer")?.querySelector(`.page[data-page-number="${pageNumber}"]`);if(!page)return;
  page.querySelector(":scope > .paper-rag-annotation-layer")?.remove();
  const layer=document.createElement("div");layer.className="paper-rag-annotation-layer";page.appendChild(layer);
  annotations.filter(a=>a.page===pageNumber).forEach(annotation=>(annotation.rects||[]).forEach(rect=>{
    const width=page.clientWidth,height=page.clientHeight;
    const mark=document.createElement("div");mark.className="annotation-mark";mark.style.left=`${rect.x*width}px`;mark.style.top=`${rect.y*height}px`;mark.style.width=`${rect.width*width}px`;mark.style.height=`${rect.height*height}px`;mark.title=annotation.note||annotation.selected_text;mark.onclick=()=>showNotes(annotation.id);layer.appendChild(mark);
  }));
}

function captureSelection() {
  const selection=window.getSelection(), range=selection&&!selection.isCollapsed?selection.getRangeAt(0):null;
  const anchor=selection?.anchorNode?.nodeType===Node.ELEMENT_NODE?selection.anchorNode:selection?.anchorNode?.parentElement;
  let page=anchor?.closest?.(".pdfViewer .page");
  if(!page&&range){const rect=range.getBoundingClientRect();page=document.elementFromPoint(rect.left+2,rect.top+Math.min(2,rect.height/2))?.closest?.(".pdfViewer .page");}
  if(!selection||selection.isCollapsed||!page){ $("selectionBar").classList.add("hidden"); return; }
  const text=selection.toString().trim();if(!text)return;const bounds=page.getBoundingClientRect();
  const rects=[...selection.getRangeAt(0).getClientRects()].filter(r=>r.width&&r.height&&r.right>bounds.left&&r.left<bounds.right&&r.bottom>bounds.top&&r.top<bounds.bottom).map(r=>({x:Math.max(0,r.left-bounds.left)/bounds.width,y:Math.max(0,r.top-bounds.top)/bounds.height,width:Math.min(r.width,bounds.width)/bounds.width,height:Math.min(r.height,bounds.height)/bounds.height}));
  selectionSnapshot={text,rects,page:Number(page.dataset.pageNumber)}; $("selectionPreview").textContent=text; $("selectionBar").classList.remove("hidden");
}

function showDialog(title,html){$("dialogTitle").textContent=title;$("dialogBody").innerHTML=html;$("toolDialog").showModal();}
async function translateSelected(){
  if(!selectionSnapshot){showDialog("滑动翻译",'<p>先在论文页面中拖动选中文字。</p>');return;}
  showDialog("滑动翻译",'<p>正在使用你配置的模型 API 翻译…</p>');
  try{const result=await api("/api/workbench/translate",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text:selectionSnapshot.text})});showDialog("滑动翻译",`<div class="tool-result">${escapeHtml(result.translation)}</div><p><button id="saveTranslation" class="small-btn">保存为批注</button></p>`);$("saveTranslation").onclick=()=>createAnnotation(result.translation);}catch(error){showDialog("翻译失败",`<div class="error-card">${escapeHtml(error.message)}</div>`);}
}
async function createAnnotation(defaultNote=""){
  if(!activePaper||!selectionSnapshot){showDialog("添加批注",'<p>请先在论文页面中拖动选中文字。</p>');return;}
  const note=prompt("输入批注",defaultNote);if(note===null)return;
  try{const record=await api("/api/annotations",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({paper_id:activePaper.paper_id,paper_title:paperLabel(activePaper),page:selectionSnapshot.page,selected_text:selectionSnapshot.text,note,color:"yellow",rects:selectionSnapshot.rects})});annotations.push(record);renderAnnotations(record.page);}
  catch(error){showDialog("保存失败",`<div class="error-card">${escapeHtml(error.message)}</div>`);}
}
async function showNotes(focusId=""){
  if(!activePaper){showDialog("批注",'<p>请先打开一篇论文。</p>');return;}annotations=(await api(`/api/annotations?paper_id=${activePaper.paper_id}`)).annotations;
  const html=annotations.length?annotations.map(a=>`<div class="note-card" ${a.id===focusId?'autofocus':''}><strong>第 ${a.page} 页</strong><blockquote>${escapeHtml(a.selected_text)}</blockquote><div>${escapeHtml(a.note)}</div><div class="note-actions"><button class="small-btn note-jump" data-page="${a.page}">查看</button><button class="small-btn note-delete" data-id="${a.id}">删除</button></div></div>`).join(""):'<p>这篇论文还没有批注。</p>';
  showDialog("本地批注",html+'<p><a href="/api/annotations/export">导出全部批注（Markdown）</a></p>');
  document.querySelectorAll(".note-jump").forEach(b=>b.onclick=()=>{$("toolDialog").close();navigatePage(b.dataset.page)});
  document.querySelectorAll(".note-delete").forEach(b=>b.onclick=async()=>{await api(`/api/annotations/${b.dataset.id}`,{method:"DELETE"});annotations=annotations.filter(a=>a.id!==b.dataset.id);showNotes();renderAnnotations(currentPage)});
}

function addMessage(role,text,error=false){
  $("welcome")?.remove();const wrapper=document.createElement("div");wrapper.className=`message ${role}`;wrapper.innerHTML=`<div class="role">${role==="user"?"你":"PaperRAG"}</div><div class="bubble ${error?"error-card":""}">${renderText(text)}</div>`;$("messages").appendChild(wrapper);$("messages").scrollTop=$("messages").scrollHeight;return wrapper.querySelector(".bubble");
}
async function sendMessage(prefill){
  if(sending)return;const text=(prefill??$("question").value).trim();if(!text)return;$("question").value="";addMessage("user",text);conversation.push({role:"user",content:text});sending=true;$("send").disabled=true;
  const chosen=papers.filter(p=>selected.has(p.paper_id));const scope=chosen.length?`本次严格限定为：${chosen.map(p=>paperLabel(p)).join("；")}`:"本次范围：全部已索引论文";const bubble=addMessage("assistant",`${scope}\n\n正在检索…`);
  try{const result=await api("/api/workbench/chat",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({model:"paper-rag-all",messages:conversation,stream:false,paper_ids:[...selected]})});const answer=result.choices?.[0]?.message?.content||"服务未返回回答";bubble.innerHTML=renderText(answer);conversation.push({role:"assistant",content:answer});}
  catch(error){bubble.classList.add("error-card");bubble.textContent=`无法完成问答：${error.message}`;}finally{sending=false;$("send").disabled=false;$("messages").scrollTop=$("messages").scrollHeight;}
}

function activateMobile(id){if(innerWidth>850)return;document.querySelectorAll(".pane").forEach(p=>p.classList.toggle("mobile-active",p.id===id));document.querySelectorAll(".mobile-tabs button").forEach(b=>b.classList.toggle("active",b.dataset.pane===id));}
async function load(){
  try{const [paperData,state]=await Promise.all([api("/papers"),api("/api/setup/state")]);papers=paperData.papers;$("statusDot").classList.add("ready");$("statusText").textContent=`${papers.length} 篇论文`;$("chatboxLink").href=state.chatbox_link||"/setup";renderTree();updateScope();}
  catch(error){$("statusText").textContent="索引未就绪";$("paperTree").innerHTML=`<div class="error-card">${escapeHtml(error.message)}</div>`;}
}

$("paperSearch").addEventListener("input",()=>{if($("paperSearch").value) visiblePapers().forEach(p=>collapsedLibraries.delete(p.library||"默认论文库"));renderTree()});
$("clearSelection").onclick=()=>{selected.clear();updateScope();renderTree()};
$("selectVisible").onclick=()=>{visiblePapers().forEach(p=>selected.add(p.paper_id));updateScope();renderTree()};
$("toggleSidebar").onclick=()=>document.querySelector(".workspace").classList.toggle("library-collapsed");
$("prevPage").onclick=()=>navigatePage(currentPage-1);$("nextPage").onclick=()=>navigatePage(currentPage+1);$("pageInput").onchange=e=>navigatePage(e.target.value);
$("openExternal").onclick=()=>activePaper&&window.open(`/pdf/${activePaper.paper_id}`,"_blank");
$("openZotero").onclick=()=>{if(activePaper?.zotero_select_uri)window.location.href=activePaper.zotero_select_uri};
$("translateSelection").onclick=$("selectionTranslate").onclick=translateSelected;$("selectionAnnotate").onclick=()=>createAnnotation();$("openNotes").onclick=()=>showNotes();
$("readerBody").addEventListener("pointerup",()=>setTimeout(captureSelection,0));
document.addEventListener("selectionchange",()=>{clearTimeout(window.__paperSelection);window.__paperSelection=setTimeout(captureSelection,140)});
$("send").onclick=()=>sendMessage();$("question").addEventListener("keydown",e=>{if(e.ctrlKey&&e.key==="Enter")sendMessage()});document.querySelectorAll(".prompt").forEach(b=>b.onclick=()=>sendMessage(b.textContent));
$("messages").addEventListener("click",e=>{const link=e.target.closest("a[data-paper]");if(!link)return;e.preventDefault();const paper=papers.find(p=>p.paper_id===link.dataset.paper);if(paper)openPaper(paper)});
document.querySelectorAll(".mobile-tabs button").forEach(b=>b.onclick=()=>activateMobile(b.dataset.pane));
window.addEventListener("resize",()=>{clearTimeout(resizeTimer);resizeTimer=setTimeout(()=>{if(pdfViewer){const page=currentPage;pdfViewer.currentScaleValue="page-width";navigatePage(page);}},180)});
load();
