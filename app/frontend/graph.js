(() => {
    const panel = document.getElementById("graph");
    if (!panel) return;
    const el = id => document.getElementById("graph-" + id);
    const palette = {
        company:["公司","#13564c",34], matter:["事项","#6d9147",26],
        document:["材料","#5082a0",19], publisher:["发布者","#ac7840",23],
        claim:["说法","#7b70a4",17], excerpt:["证据片段","#8f9c9a",14],
        finding:["核验判断","#b45d48",24], other:["其他","#727d80",18]
    };
    const params = new URLSearchParams(location.search);
    const graphForm = panel.querySelector("form");
    graphForm.elements.clock.value = params.get("clock") || "public";
    const overview = new Set(["company","matter","document","publisher"]);
    let network, data, busy = false, mode = "overview", fitNeeded = false;
    const detail = el("detail");
    const search = el("search");
    function append(parent, tag, value) {
        const item = document.createElement(tag);
        item.textContent = value;
        parent.append(item);
        return item;
    }
    function choose(node, center) {
        network.elements().removeClass("dim chosen incident");
        if (node && node.length) {
            network.elements().difference(node.closedNeighborhood()).addClass("dim");
            node.addClass("chosen");
            node.connectedEdges().addClass("incident");
            if (center) network.animate({center:{eles:node}, zoom:Math.max(1,network.zoom())},{duration:180});
        }
        detail.replaceChildren();
        if (!node || !node.length) {
            append(detail,"h2","节点与关系");
            append(detail,"p","点选节点查看相邻关系和依据。拖动节点调整位置，滚轮缩放。");
            const companies = network.nodes('[group="company"]').sort((a,b) => a.data("label").localeCompare(b.data("label"),"zh"));
            if (companies.length) append(detail,"small","跟踪公司 · " + companies.length);
            companies.forEach(company => {
                append(detail,"button",company.data("label")).onclick = () => choose(company,true);
            });
            return;
        }
        const d = node.data();
        append(detail,"small",d.types.join(" · "));
        append(detail,"h2",d.label);
        if (d.anchor) {
            const link = append(detail,"a",d.group === "document" ? "查看材料原文 ↗" : "定位原文片段 ↗");
            link.href = "#" + d.anchor;
        }
        if (d.company && (data.last || params.has("batch"))) {
            const query = new URLSearchParams(params);
            query.set("until",data.until === "库内最新" ? [data.last,new Date().toLocaleString("sv-SE").slice(0,16)].sort().pop() : data.until);
            query.set("askCompany",d.company);
            query.set("askQuery",d.query);
            const question = d.question;
            query.set("question",question);
            append(detail,"a","就此材料提问").href = "/?" + query + "#research";
            const brief = new URLSearchParams({company:d.company,start:data.start+" 00:00",end:query.get("until")});
            for (const key of ["clock","batch","side"]) if (params.has(key)) brief.set(key,params.get(key));
            append(detail,"p","");
            append(detail,"a","查看同一时点简报").href = "/brief?" + brief;
        }
        for (const [key,value] of d.attributes) {
            append(detail,"small",key);
            append(detail,"p",value);
        }
        append(detail,"small","相邻关系");
        node.connectedEdges().forEach(edge => {
            const outgoing = edge.source().same(node);
            const next = outgoing ? edge.target() : edge.source();
            const button = append(detail,"button",(outgoing ? "→ " : "← ") + edge.data("label") + " · " + next.data("label"));
            button.onclick = () => choose(next,true);
        });
    }
    function matches() {
        const list = el("matches");
        list.replaceChildren();
        const term = search.value.trim().toLocaleLowerCase();
        if (!term || !network) return;
        const found = network.nodes().filter(n => n.data("label").toLocaleLowerCase().includes(term));
        append(list,"small",found.length + " 个匹配" + (found.length > 30 ? " · 显示前 30 个" : ""));
        found.slice(0,30).forEach(n => {
            append(list,"button",n.data("label")).onclick = () => choose(n,true);
        });
    }
    function render() {
        if (network) network.destroy();
        const compact = mode === "overview";
        const nodes = data.nodes.filter(n => !compact || overview.has(n.group));
        const ids = new Set(nodes.map(n => n.id));
        const edges = data.edges.filter(e => ids.has(e.source) && ids.has(e.target) && (compact || !e.projected));
        const elements = nodes.map((n,i) => {
            const [,color,size] = palette[n.group];
            const angle = i * 2.4, radius = 65 * Math.sqrt(i+1);
            const caption = compact && n.group === "document" ? n.attributes.find(([k])=>k==="材料编号")?.[1] : n.label;
            return {data:{...n,color,size,caption:caption || n.label},position:{x:Math.cos(angle)*radius,y:Math.sin(angle)*radius}};
        }).concat(edges.map((e,i) => ({data:{...e,id:"e"+i}})));
        network = cytoscape({
            container:el("canvas"), elements, layout:{name:"preset"},minZoom:0.04,maxZoom:4,
            style:[
                {selector:"node",style:{"background-color":"data(color)",width:"data(size)",height:"data(size)",
                    label:"data(caption)","font-family":"Microsoft YaHei UI, sans-serif","font-size":12,color:"#183a36",
                    "text-valign":"bottom","text-margin-y":4,"text-wrap":"ellipsis","text-max-width":145,
                    "text-background-color":"#f8faf5","text-background-opacity":0.92,"text-background-padding":2}},
                {selector:"edge",style:{width:1.4,"line-color":"#a2b5ab","target-arrow-color":"#92a99d",
                    "target-arrow-shape":"triangle","curve-style":"bezier","arrow-scale":0.7}},
                {selector:"node[?changed]",style:{"border-width":4,"border-color":"#b66a12"}},
                {selector:"edge[?changed]",style:{width:3,"line-color":"#bd701d","target-arrow-color":"#bd701d"}},
                {selector:"node[?prior]",style:{"border-style":"dashed","border-width":4,"border-color":"#885684"}},
                {selector:"edge.incident",style:{label:"data(label)","font-size":10,"text-rotation":"autorotate",
                    "text-background-color":"#f8faf5","text-background-opacity":1,"line-color":"#40776c"}},
                {selector:".chosen",style:{"border-width":4,"border-color":"#dfad49"}},
                {selector:".dim",style:{opacity:0.18}}
            ]
        });
        network.on("tap","node",event => choose(event.target,false));
        network.on("tap",event => {if (event.target === network) choose(null,false);});
        network.on("tap","edge",event => {
            const edge = event.target;
            choose(edge.source(),false);
            append(detail,"p",edge.source().data("label") + " → " + edge.data("label") + " → " + edge.target().data("label"));
        });
        if (nodes.length > 650) {
            network.layout({name:"grid",padding:35,avoidOverlap:true,nodeDimensionsIncludeLabels:true}).run();
        } else if (nodes.length) network.layout({name:"cose",animate:false,randomize:false,fit:true,padding:35,
            nodeDimensionsIncludeLabels:true,componentSpacing:42,idealEdgeLength:60,nodeRepulsion:4200,
            numIter:nodes.length > 250 ? 180 : 500}).run();
        function readableLabels() {
            const font = Math.max(13,Math.min(compact ? 29 : 21,11/network.zoom()));
            network.style().selector("node").style("font-size",font).update();
        }
        network.on("zoom",readableLabels);
        readableLabels();
        el("status").textContent = nodes.length ? "" : "当前时点没有材料。可在材料录入中导入，或调整披露时点。";
        el("count").textContent = data.until + "　·　" + nodes.length + " 个节点　/　" + edges.length + " 条关系";
        const batchLine = el("batch");
        batchLine.replaceChildren();
        append(batchLine,"span",data.scope + "　·　已追溯报道起点 " + data.roots + " 份，出处待核 " + data.unknown + " 条说法。 ");
        if (params.has("batch")) {
            append(batchLine,"span",data.comparison === "已比较" ? "橙色标记本批"+data.direction+"，紫色虚线标记被对照的旧依据。 " : "本批缺少已记录的图谱差异。 ");
            const alternate = new URLSearchParams(params);
            const before = params.get("side")==="before";
            alternate.set("side",before ? "after" : "before");
            append(batchLine,"a",before ? "切到入库后" : "切到入库前").href="/?"+alternate+"#graph";
            const clockSwitch = new URLSearchParams(params);
            const received = clockSwitch.get("clock") === "received";
            clockSwitch.set("clock",received ? "public" : "received");
            append(batchLine,"a",received ? "　按公开口径看本批" : "　按接收口径看本批").href="/?"+clockSwitch+"#graph";
        } else if (data.latestBatch) {
            append(batchLine,"a","查看最近一批变化").href="/?batch="+data.latestBatch+"&clock="+graphForm.elements.clock.value+"#graph";
        }
        append(batchLine,"a","　选择其他批次").href="/batches";
        if (graphForm.elements.clock.value === "received") append(batchLine,"small"," 按系统首次新增批次的接收分钟回放；旧库中接收时间未知的材料不计入。");
        const legend = el("legend");
        legend.replaceChildren();
        for (const group of new Set(nodes.map(n=>n.group))) {
            const [label,color] = palette[group];
            const span = append(legend,"span",label);
            const dot = document.createElement("i");
            dot.style.background = color;
            span.prepend(dot);
        }
        choose(null,false);
        matches();
    }
    async function activate() {
        if (location.hash !== "#graph" || busy) return;
        if (network) {
            network.resize();
            if (fitNeeded) {network.fit(undefined,35);fitNeeded=false;}
            return;
        }
        busy = true;
        try {
            if (!window.cytoscape) await new Promise((resolve,reject) => {
                const script = document.createElement("script");
                script.src = "/assets/cytoscape.js";
                script.onload = resolve;
                script.onerror = () => reject(new Error("无法加载本地图谱组件。"));
                document.head.append(script);
            });
            const query = new URLSearchParams(location.search);
            const response = await fetch("/api/graph?" + query);
            if (!response.ok && response.status !== 503) throw new Error("图谱读取失败，请刷新重试。");
            data = await response.json();
            if (data.error) throw new Error(data.error);
            if (location.hash === "#graph") render();
        } catch (error) {
            el("status").textContent = error.message;
        } finally {busy=false;}
    }
    panel.querySelectorAll("[data-mode]").forEach(button => button.onclick = () => {
        mode = button.dataset.mode;
        panel.querySelectorAll("[data-mode]").forEach(b=>b.setAttribute("aria-pressed",String(b===button)));
        if (data && !data.error) render();
    });
    panel.querySelectorAll("[data-zoom]").forEach(button => button.onclick = () => {
        if (!network) return;
        if (button.dataset.zoom === "fit") {network.fit(undefined,35);choose(null,false);return;}
        network.zoom({level:network.zoom()*(button.dataset.zoom === "in" ? 1.4 : 1/1.4),
            renderedPosition:{x:network.width()/2,y:network.height()/2}});
    });
    search.oninput = matches;
    window.addEventListener("hashchange",activate);
    new ResizeObserver(() => {
        if (!network) return;
        if (panel.hidden) fitNeeded = true;
        else network.resize();
    }).observe(el("canvas"));
    activate();
})();
