const assert = require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm'),ts=require('typescript');
const timers=new Map();let timerId=0;
class MarkdownView {}
class TFile {}
class RadarView {constructor(){this.rendered=[];this.insufficient=0;}showLoading(){}clearLoading(){}resetForContext(){}showInsufficientContext(){this.insufficient++;}renderRadarResults(...args){this.rendered.push(args);}showScanCancelled(){} }
function load(file,modules={}){const exports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync(file,'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText,{exports,require:n=>modules[n]||{},console,window:{setTimeout(fn){timers.set(++timerId,fn);return timerId;},clearTimeout(id){timers.delete(id);}}});return exports;}
const obsidian={MarkdownView,TFile,debounce:fn=>{const callback=()=>fn();callback.cancel=()=>{};return callback;}};
const ContextEngine=load('src/core/context.ts',{'../utils/markdown':load('src/utils/markdown.ts')}).ContextEngine;
const Radar=load('src/core/radar.ts',{obsidian,'@codemirror/view':{},'../ui/radar-view':{RadarView,RADAR_VIEW_TYPE:'radar'},'./context':{ContextEngine},'./query-gate':load('src/core/query-gate.ts'),'./result-cache':load('src/core/result-cache.ts'),'./result-stabilizer':load('src/core/result-stabilizer.ts'),'./note-scan':load('src/core/note-scan.ts')}).RadarEngine;
(async()=>{
 const sidebar=new RadarView(),view=new MarkdownView();view.file={path:'current.md',extension:'md',basename:'current'};
 let line=0,text='First meaningful sentence';
 view.app={metadataCache:{getFileCache:()=>null,resolvedLinks:{}}};
 view.editor={getSelection:()=>'',getCursor:()=>({line,ch:0}),getLine:l=>l===line?text:'',lineCount:()=>line+1,getValue:()=>text};
 const requests=[];
 const plugin={settings:{autoTrigger:false,debounceDelay:400,topNResults:4,rankingMode:'fast'},vaultId:'v',getConnectionStatus:()=> 'connected',getExcludedPathsForQuery:()=>[],getExclusionMatcher:()=>({isExcluded:path=>path.startsWith('Private/')}),isAdaptiveFilteringEffective:()=>false,app:{vault:{getAbstractFileByPath:path=>path==='deleted.md'?null:new TFile()},workspace:{getActiveViewOfType:()=>view,getLeavesOfType:type=>type==='radar'?[{view:sidebar}]:[{view}]}},apiClient:{radarSearch:async request=>{requests.push(request);return {context_id:request.context_id,related:[{path:'Private/old.md'},{path:'public.md'},{path:'deleted.md'}],discover:[]};}}};
 const radar=new Radar(plugin);
 await radar.handleFocusTrigger(true);assert.equal(requests.length,1,'file switch remains automatic');
 assert.deepEqual(Array.from(sidebar.rendered.at(-1)[0],item=>item.path),['public.md'],'excluded and physically missing paths are filtered at render');
 line=1;text='A different paragraph';radar.onCursorActivity();radar.onEditorChange(view.editor,view);await radar.handleFocusTrigger();assert.equal(requests.length,1,'auto off blocks cursor, selection and edit regardless of context jump');
 await radar.triggerFocusScan();assert.equal(requests.length,2,'explicit focus scan remains available');
 plugin.settings.autoTrigger=true;text='';await radar.handleFocusTrigger(true);assert.equal(sidebar.insufficient,1);assert.equal(requests.length,2,'insufficient text never reaches engine');
 text='Captured excerpt for the current line';const snapshot=radar.contextEngine.captureFocusSnapshot(view.editor,view);assert.equal(snapshot.rawExcerpt,text);assert.equal(snapshot.isTooShort,false);
 // Paragraph extraction stops at adjacent Markdown headings (e.g. DailyNote `## Note` / `## Event`)
 const dailyLines=['## Note','树莓派从 rpigpio 切换到 lgpiod 驱动','## Event','下午团队同步会议'];
 const dailyView=new MarkdownView();dailyView.file={path:'99_DailyNote/2025/2025-11-04.md',extension:'md',basename:'2025-11-04'};
 dailyView.app={metadataCache:{getFileCache:()=>({headings:[{heading:'Note',position:{start:{line:0}}},{heading:'Event',position:{start:{line:2}}}]}),resolvedLinks:{}}};
 dailyView.editor={getSelection:()=>'',getCursor:()=>({line:1,ch:0}),getLine:l=>dailyLines[l]??'',lineCount:()=>dailyLines.length,getValue:()=>dailyLines.join('\n')};
 const dailySnap=radar.contextEngine.captureFocusSnapshot(dailyView.editor,dailyView);
 assert.equal(dailySnap.context.heading,'Note');
 assert.equal(dailySnap.cleanedText,'树莓派从 rpigpio 切换到 lgpiod 驱动');
 assert.ok(!dailySnap.cleanedText.includes('Note') && !dailySnap.cleanedText.includes('Event'),'template headings must not bleed into paragraph text');
 radar.activeSearch={scope:'note',id:10};radar.lastRenderedScope='focus';radar.invalidateForSettingsChange();radar.invalidateForSettingsChange();assert.equal(radar.refreshScopeAfterSettingsChange,'note','repeated changes retain interrupted whole-note scope');
 // DOM-level source excerpt, basename breadcrumb, 4-chip cap, and disconnected state cleanup.
 const ActualView=load('src/ui/radar-view.ts',{obsidian:{ItemView:class{},Platform:{isDesktop:true}},'./popover-preview':{PopoverPreview:class{}},'../i18n/helpers':{t:key=>key}}).RadarView;
 const makeEl=()=>{const classes=new Set(),attrs={},children=[];const el={classes,attrs,children,text:'',disabled:false,setAttribute(k,v){attrs[k]=v;},removeAttribute(k){delete attrs[k];},setText(v){el.text=v;},addClass(...cs){cs.forEach(c=>classes.add(c));},removeClass(...cs){cs.forEach(c=>classes.delete(c));},toggleClass(c,flag){if(flag)classes.add(c);else classes.delete(c);},empty(){children.length=0;},createDiv(opts){const c=makeEl();if(opts?.text)c.text=opts.text;children.push(c);return c;},createEl(_t,opts){const c=makeEl();if(opts?.text)c.text=opts.text;children.push(c);return c;},createSpan(opts){const c=makeEl();if(opts?.text)c.text=opts.text;children.push(c);return c;},addEventListener(){},querySelectorAll(){return [];},classList:{add(...cs){cs.forEach(c=>classes.add(c));}}};return el;};
 const actual=Object.create(ActualView.prototype);
 actual.contextSourceEl=makeEl();
 actual.updateContextBreadcrumb('99_DailyNote/2025/2025-11-04.md','Note','paragraph',text);
 assert.equal(actual.contextSourceEl.text,'2025-11-04 · CONTEXT_PARAGRAPH');
 assert.equal(actual.contextSourceEl.attrs.title,undefined,'omit native title to avoid duplicate Obsidian tooltips');
 assert(actual.contextSourceEl.attrs['aria-label'].includes('99_DailyNote/2025/2025-11-04.md › Note'));
 assert(actual.contextSourceEl.attrs['aria-label'].includes(text));
 // Context chips cap at 4
 actual.chipsContainerEl=makeEl();
 actual.plugin={radar:{focusChipTerm(){},excludeChipTerm(){}},getConnectionStatus:()=>'disconnected',getIndexingState:()=>({active:false}),settings:{backendMode:'local',backendPath:'engine'},apiClient:{lastHealthResponse:null}};
 actual.renderQueryChips(['a','b','c','d','e','f']);
 assert.equal(actual.chipsContainerEl.children.length,4,'context chips cap at 4');
 // Disconnected status disables search/scan controls, clears stale errors/chips, and hides empty content area
 actual.scanNoteBtnEl=makeEl();actual.searchInputEl=makeEl();actual.searchErrorEl=makeEl();actual.searchInfoEl=makeEl();actual.contentAreaEl=makeEl();actual.relatedContainerEl=makeEl();actual.discoverContainerEl=makeEl();actual.stateBannerEl=makeEl();actual.indicatorEl=makeEl();actual.statusTextEl=makeEl();
 actual.updateStatus('disconnected');
 assert.equal(actual.scanNoteBtnEl.disabled,true);
 assert.equal(actual.searchInputEl.disabled,true);
 assert.ok(actual.contentAreaEl.classes.has('is-hidden'),'empty content area hidden when disconnected');
 assert.ok(actual.searchErrorEl.classes.has('is-hidden'),'stale search error hidden when disconnected');
 assert.ok(actual.chipsContainerEl.classes.has('is-hidden'),'stale chips hidden when disconnected');
 actual.updateStatus('connected');
 assert.equal(actual.scanNoteBtnEl.disabled,false);
 assert.equal(actual.searchInputEl.disabled,false);
 assert.ok(!actual.contentAreaEl.classes.has('is-hidden'),'content area restored when connected');
 // Discover collapse remains applied when results become visible again after a refresh.
 actual.discoverSectionEl=makeEl();actual.discoverContainerEl=makeEl();actual.discoverToggleBtnEl=makeEl();actual.isDiscoverCollapsed=true;
 actual.applyDiscoverCollapseState();
 assert.ok(actual.discoverContainerEl.classes.has('is-hidden'),'collapsed Discover results remain hidden');
 actual.updateDiscoverVisibility(true);
 assert.ok(!actual.discoverSectionEl.classes.has('is-hidden'),'Discover section returns when results exist');
 assert.ok(actual.discoverContainerEl.classes.has('is-hidden'),'visibility refresh preserves collapsed state');
 actual.isDiscoverCollapsed=false;actual.updateDiscoverVisibility(true);
 assert.ok(!actual.discoverContainerEl.classes.has('is-hidden'),'expanded Discover results become visible');
 assert.match(fs.readFileSync('src/styles.css','utf8'), /\.semantix-card-list\.is-hidden[\s\S]*display:\s*none/,'collapsed Discover list has a hiding rule');
 assert.match(fs.readFileSync('src/styles.css','utf8'), /\.semantix-content-area[\s\S]*scrollbar-gutter:\s*stable/,'result area reserves scrollbar width');
 // Syncing during active indexing shows STATUS_INDEXING (not Connecting), keeps controls usable when connected, and replaces empty hint
 actual.plugin.getConnectionStatus=()=>'connected';
 actual.plugin.getIndexingState=()=>({active:true,current:10,total:50,label:'sync'});
 actual.updateStatus('syncing');
 assert.equal(actual.statusTextEl.text,'STATUS_INDEXING');
 assert.equal(actual.scanNoteBtnEl.disabled,false,'controls remain usable while connected engine syncs');
 assert.equal(actual.searchInputEl.disabled,false);
 assert.equal(actual.relatedContainerEl.children.at(-1)?.text,'INDEXING_EMPTY_HINT');
 // Active search hides redundant Context Chips, and snippet display cleans raw markdown code fences
 actual.renderedItems=new WeakMap();actual.discoverSectionEl=makeEl();actual.relatedHeaderEl=makeEl();actual.clearLoading=()=>{};
 actual.renderRadarResults([],[],undefined,undefined,'升级',[],false,undefined,'search',['升级']);
 assert.ok(actual.chipsContainerEl.classes.has('is-hidden'),'chips hidden in active search mode');
 assert.equal(actual.cleanSnippetForDisplay('```bash #系统升级 sudo apt update'),'#系统升级 sudo apt update');
 console.log('radar UX: auto-off semantics, explicit/file scans, empty context, heading boundary, breadcrumb, 4-chip cap, disconnected/indexing cleanup passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
