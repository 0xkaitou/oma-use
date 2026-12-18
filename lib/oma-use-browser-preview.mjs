import { readFile } from 'node:fs/promises';
import { once } from 'node:events';
import { setTimeout as delay } from 'node:timers/promises';

const [portFile, tabUrl] = process.argv.slice(2);
const captureIntervalMs = 250;

async function devToolsEndpoint(path) {
    const [port, browserPath, extra] = (await readFile(path, 'utf8')).trim().split(/\r?\n/);
    if (extra !== undefined || !/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535 ||
        !/^\/devtools\/browser\/[\da-z-]+$/i.test(browserPath)) {
        throw new Error('Invalid Chromium DevToolsActivePort file');
    }
    return `ws://127.0.0.1:${port}${browserPath}`;
}

async function preview() {
    const requested = new URL(tabUrl);
    if (!['http:', 'https:'].includes(requested.protocol) || requested.username || requested.password) {
        throw new Error('The tab URL must be an HTTP or HTTPS page without embedded credentials');
    }
    if (typeof WebSocket !== 'function') {
        throw new Error('Node.js 22 or newer is required for Chromium previews');
    }

    const socket = new WebSocket(await devToolsEndpoint(portFile));
    const pending = new Map();
    let sequence = 0;
    let tabSession;
    let latestFrame;
    let originChanged = false;

    socket.addEventListener('message', ({ data }) => {
        const response = JSON.parse(data);
        const request = pending.get(response.id);
        if (request) {
            if (response.error) request.reject(new Error(`${request.method} failed`));
            else request.resolve(response.result);
        }
        if (!tabSession || response.sessionId !== tabSession) return;
        if (response.method === 'Page.frameNavigated' && !response.params.frame.parentId) {
            latestFrame = undefined;
            if (new URL(response.params.frame.url).origin !== requested.origin) originChanged = true;
        }
        if (response.method === 'Page.screencastFrame') {
            if (!originChanged) latestFrame = Buffer.from(response.params.data, 'base64');
            socket.send(JSON.stringify({
                id: ++sequence,
                method: 'Page.screencastFrameAck',
                params: {sessionId: response.params.sessionId},
                sessionId: tabSession,
            }));
        }
    });
    socket.addEventListener('close', () => {
        for (const request of pending.values()) request.reject(new Error('Chromium disconnected'));
    });

    async function request(method, params = {}, sessionId) {
        const id = ++sequence;
        const response = new Promise((resolve, reject) => {
            pending.set(id, {method, resolve, reject});
        });
        try {
            socket.send(JSON.stringify({id, method, params, sessionId}));
            return await Promise.race([
                response,
                delay(5000, undefined, {ref: false}).then(() => { throw new Error(`${method} timed out`); }),
            ]);
        } finally {
            pending.delete(id);
        }
    }

    try {
        await Promise.race([
            once(socket, 'open'),
            once(socket, 'error').then(() => { throw new Error('Chromium refused the debugging connection'); }),
            delay(45000, undefined, {ref: false}).then(() => { throw new Error('Chromium approval timed out'); }),
        ]);
        const {targetInfos} = await request('Target.getTargets');
        const destinations = targetInfos.filter((target) => target.type === 'page' && target.url === requested.href);
        if (destinations.length !== 1) {
            throw new Error('Open exactly one browser tab with the requested URL before starting the preview');
        }
        ({sessionId: tabSession} = await request('Target.attachToTarget', {targetId: destinations[0].targetId, flatten: true}));

        async function checkedDocument() {
            const {frameTree: {frame}} = await request('Page.getFrameTree', {}, tabSession);
            const address = new URL(frame.url);
            if (originChanged || address.origin !== requested.origin) {
                throw new Error('The previewed tab left the requested origin');
            }
            return frame.loaderId;
        }

        await request('Page.enable', {}, tabSession);
        const options = {format: 'jpeg', quality: 70, maxWidth: 1280, maxHeight: 900};
        let document = await checkedDocument();
        await request('Page.startScreencast', options, tabSession);

        while (socket.readyState === WebSocket.OPEN) {
            // Verify the current document before publishing a frame. Repeat the last frame
            // while Chromium has no changes so the viewer can display a static tab.
            const currentDocument = await checkedDocument();
            if (document !== currentDocument) {
                // Chromium can leave a hidden tab's screencast attached to the old surface.
                await request('Page.stopScreencast', {}, tabSession);
                latestFrame = undefined;
                await request('Page.startScreencast', options, tabSession);
                document = currentDocument;
            }
            if (latestFrame && !process.stdout.write(latestFrame)) {
                await once(process.stdout, 'drain');
            }
            await delay(captureIntervalMs);
        }
    } finally {
        socket.close();
    }
}

process.stdout.on('error', (error) => {
    if (error.code === 'EPIPE') process.exit(0);
    throw error;
});

preview().catch((error) => {
    console.error(`oma-use bg browser-preview: ${error.message}`);
    process.exitCode = 1;
});
