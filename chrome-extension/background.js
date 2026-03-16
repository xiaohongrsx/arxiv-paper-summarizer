const DEFAULT_PORT = 18090;

function getApiBase() {
	return `http://localhost:${DEFAULT_PORT}`;
}

function toArxivPdfUrl(url) {
	let pdfUrl = url.replace(/\/abs\//, "/pdf/");
	if (!pdfUrl.endsWith(".pdf")) {
		pdfUrl = pdfUrl.replace(/\/?$/, ".pdf");
	}
	return pdfUrl;
}

chrome.runtime.onInstalled.addListener(() => {
	chrome.contextMenus.create({
		id: "summarize-paper",
		title: "📄 用 Cursor 总结这篇论文",
		documentUrlPatterns: [
			"*://arxiv.org/pdf/*",
			"*://arxiv.org/abs/*",
		],
	});
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
	if (info.menuItemId !== "summarize-paper") return;

	const pdfUrl = toArxivPdfUrl(tab.url);

	try {
		const resp = await fetch(`${getApiBase()}/summarize`, {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ url: pdfUrl }),
		});

		if (!resp.ok) {
			const err = await resp.json().catch(() => ({}));
			throw new Error(err.detail || `HTTP ${resp.status}`);
		}

		const data = await resp.json();

		chrome.notifications.create({
			type: "basic",
			iconUrl: "icons/icon128.png",
			title: "论文总结已启动",
			message: `已下载 ${data.filename}，Cursor Agent 正在总结...`,
		});
	} catch (err) {
		chrome.notifications.create({
			type: "basic",
			iconUrl: "icons/icon128.png",
			title: "出错了",
			message:
				err.message === "Failed to fetch"
					? "无法连接本地服务，请确保 python server.py 已启动"
					: err.message,
		});
	}
});
