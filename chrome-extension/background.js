const DEFAULT_PORT = 18090;
const MENU_ID = "summarize-paper";

chrome.runtime.onInstalled.addListener(() => {
	chrome.contextMenus.create(
		{
			id: MENU_ID,
			title: "用 Cursor 总结这个 PDF",
			contexts: ["all"],
		},
		() => {
			if (chrome.runtime.lastError) {
				chrome.contextMenus.update(MENU_ID, {
					title: "用 Cursor 总结这个 PDF",
					contexts: ["all"],
				});
			}
		}
	);
});

function isArxivPdfPath(hostname, pathname) {
	const host = (hostname || "").toLowerCase();
	if (host !== "arxiv.org" && !host.endsWith(".arxiv.org")) {
		return false;
	}
	return /^\/pdf\/[^/]+(?:\.pdf)?$/.test(pathname);
}

function isPdfUrl(url) {
	try {
		const parsed = new URL(url || "");
		const pathname = decodeURIComponent(parsed.pathname || "").toLowerCase();
		return pathname.endsWith(".pdf") || isArxivPdfPath(parsed.hostname, pathname);
	} catch {
		return false;
	}
}

function resolvePdfUrl(url) {
	const parsed = new URL(url);
	parsed.hash = "";
	return parsed.toString();
}

function detectSourceKind(url) {
	try {
		const parsed = new URL(url || "");
		return parsed.protocol === "file:" ? "local_pdf" : "direct_pdf";
	} catch {
		return "direct_pdf";
	}
}

async function handleSummarize(pageUrl, tabTitle = "") {
	if (!isPdfUrl(pageUrl)) {
		chrome.notifications.create({
			type: "basic",
			iconUrl: "icons/icon128.png",
			title: "不是 PDF 标签页",
			message: "请在浏览器中打开一个 PDF 标签页；若是本地 file:/// PDF，请先允许扩展访问文件网址",
		});
		return;
	}

	const pdfUrl = resolvePdfUrl(pageUrl);
	const sourceKind = detectSourceKind(pdfUrl);
	const apiUrl = `http://127.0.0.1:${DEFAULT_PORT}/summarize`;

	try {
		const resp = await fetch(apiUrl, {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				url: pdfUrl,
				source_url: pdfUrl,
				tab_title: tabTitle,
				page_title: tabTitle,
				source_kind: sourceKind,
			}),
		});

		if (resp.status === 409) {
			const err = await resp.json().catch(() => ({}));
			chrome.notifications.create({
				type: "basic",
				iconUrl: "icons/icon128.png",
				title: "任务已在进行中",
				message: err.detail || "该论文正在处理中，请勿重复提交",
			});
			return;
		}

		if (!resp.ok) {
			const err = await resp.json().catch(() => ({}));
			throw new Error(err.detail || `HTTP ${resp.status}`);
		}

		const data = await resp.json();
		const label = data.original_filename || data.filename || data.task_id || "PDF";
		chrome.notifications.create({
			type: "basic",
			iconUrl: "icons/icon128.png",
			title: "PDF 总结已启动",
			message: `已提交 ${label}，Cursor Agent 正在总结...`,
		});
	} catch (err) {
		const msg = err.message === "Failed to fetch"
			? "无法连接本地服务，请确保 python server.py 已启动"
			: err.message;
		chrome.notifications.create({
			type: "basic",
			iconUrl: "icons/icon128.png",
			title: "出错了",
			message: msg,
		});
	}
}

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
	if (info.menuItemId !== MENU_ID) return;
	const pageUrl = info.pageUrl || (tab && tab.url) || "";
	const tabTitle = (tab && tab.title) || "";
	await handleSummarize(pageUrl, tabTitle);
});

chrome.action.onClicked.addListener(async (tab) => {
	const pageUrl = tab.url || "";
	const tabTitle = tab.title || "";
	await handleSummarize(pageUrl, tabTitle);
});
