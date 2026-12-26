// Drives the built app in Chrome: node smoke.mjs [url]. Writes reports/downtown-browser.json and screenshots.
// Set CHROME to a Chrome or Chromium binary; otherwise the installed Google Chrome is used.
import assert from 'node:assert/strict'
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import { gzipSync } from 'node:zlib'
import { chromium } from 'playwright-core'

const url = process.argv[2] ?? 'http://127.0.0.1:4173/'
const reports = new URL('../reports/', import.meta.url).pathname
const shots = `${reports}screenshots/`
mkdirSync(shots, { recursive: true })

const TOWER = 'rigis2022-5351'
const NO_HEIGHT = 'rigis2022-461446'
const REVIEW = [
	5351, 297893, 297891, 297889, 297878, 297815, 297912, 297716, 297690, 24920, 24878, 297850, 297825, 297899,
].map((n) => `rigis2022-${n}`)

const browser = await chromium.launch({
	...(process.env.CHROME ? { executablePath: process.env.CHROME } : { channel: 'chrome' }),
	args: ['--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
})
const report = { machine: `${os.cpus()[0].model}, ${os.cpus().length} threads, ${os.platform()}`, browser: `Chrome ${browser.version()}` }

async function open(context, hash = '') {
	const page = await context.newPage()
	const problems = []
	page.on('pageerror', (e) => problems.push(e.message))
	page.on('request', (r) => {
		if (!r.url().startsWith(new URL(url).origin) && !/^(data|blob):/.test(r.url())) problems.push(`external request ${r.url()}`)
	})
	await page.goto(url + hash)
	await page.waitForFunction(() => performance.getEntriesByName('openpvd-ready').length > 0, null, { timeout: 60000 })
	return { page, problems }
}

const pose = (page) => page.evaluate(() => window.openpvd.camera.position.toArray().map((v) => Math.round(v * 10) / 10))
const settle = (page) => page.waitForTimeout(900)
const details = (page) => page.locator('.details')

/** Screen point near the top of a building, where a click should hit it. */
const roofPoint = (page, id) =>
	page.evaluate((id) => {
		const { camera, features, renderer } = window.openpvd
		const [low, high] = features.get(id).bounds
		const point = camera.position.clone().set((low[0] + high[0]) / 2, high[1] * 0.8, (low[2] + high[2]) / 2).project(camera)
		const box = renderer.domElement.getBoundingClientRect()
		return { x: ((point.x + 1) / 2) * box.width, y: ((1 - point.y) / 2) * box.height }
	}, id)

async function exercise(name, options) {
	const context = await browser.newContext(options)
	const { page, problems } = await open(context)
	const touch = !!options.hasTouch
	const { width, height } = options.viewport
	const start = { x: width * 0.55, y: height * 0.4 }
	const cdp = await context.newCDPSession(page)
	const tap = ({ x, y }) => (touch ? page.touchscreen.tap(x, y) : page.mouse.click(x, y))
	await page.screenshot({ path: `${shots}${name}-home.png` })
	const home = await pose(page)

	// Dragging orbits and never selects.
	if (touch) {
		const send = (type, points) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: points })
		await send('touchStart', [start])
		for (let i = 1; i <= 10; i++) await send('touchMove', [{ x: start.x + i * 9, y: start.y }])
		await send('touchEnd', [])
	} else {
		await page.mouse.move(start.x, start.y)
		await page.mouse.down()
		await page.mouse.move(start.x + 160, start.y + 20, { steps: 10 })
		await page.mouse.up()
	}
	await settle(page)
	assert.notDeepEqual(await pose(page), home, 'drag should orbit')
	assert.equal(await details(page).count(), 0, 'drag should not select')

	// Pinch or wheel zoom changes the distance.
	const beforeZoom = await pose(page)
	if (touch) {
		const pinch = (gap) => [{ x: start.x - gap, y: start.y, id: 0 }, { x: start.x + gap, y: start.y, id: 1 }]
		const send = (type, touchPoints) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints })
		await send('touchStart', pinch(30))
		for (let i = 1; i <= 8; i++) await send('touchMove', pinch(30 + i * 8))
		await send('touchEnd', [])
	} else await page.mouse.wheel(0, -400)
	await settle(page)
	assert.notDeepEqual(await pose(page), beforeZoom, 'zoom should move the camera')
	assert.equal(await details(page).count(), 0, 'zoom should not select')

	// Reset returns to the exact home pose, from the keyboard.
	await page.getByRole('button', { name: 'Reset view' }).focus()
	await page.keyboard.press('Enter')
	await settle(page)
	assert.deepEqual(await pose(page), home, 'reset should restore home')

	// Tap selects, the URL follows, and Escape or a background tap clears.
	await tap(await roofPoint(page, TOWER))
	await details(page).waitFor()
	assert.match(page.url(), new RegExp(`#b=${TOWER}$`))
	const text = await details(page).innerText()
	for (const expected of ['111 Westminster', '110.8 m · 363 ft', 'NAVD88', '2022 LiDAR', 'RIGIS Buildings']) assert.ok(text.includes(expected), expected)
	await page.screenshot({ path: `${shots}${name}-selected.png` })
	await page.keyboard.press('Escape')
	await details(page).waitFor({ state: 'detached' })
	assert.ok(!page.url().includes('#'))
	await tap(await roofPoint(page, TOWER))
	await details(page).waitFor()
	await tap({ x: width * 0.6, y: height * 0.12 })
	await details(page).waitFor({ state: 'detached' })

	// Comparison and overlays.
	await page.getByRole('button', { name: 'Simple blocks' }).click()
	assert.ok(await page.getByText('236 buildings compared').isVisible())
	assert.deepEqual(await pose(page), home, 'comparison should keep the camera')
	await settle(page)
	await page.screenshot({ path: `${shots}${name}-blocks.png` })
	await page.getByRole('button', { name: 'LiDAR roofs' }).click()
	await page.getByLabel('Footprint outlines').check()
	await page.getByLabel('Color by source').check()
	await settle(page)
	await page.screenshot({ path: `${shots}${name}-overlays.png` })

	// Deep links: valid, missing height, and stale.
	const linked = await open(context, `#b=${TOWER}`)
	assert.ok((await details(linked.page).innerText()).includes('111 Westminster'))
	const noHeight = await open(context, `#b=${NO_HEIGHT}`)
	const unknown = await details(noHeight.page).innerText()
	assert.match(unknown, /Height\s+Unknown/)
	assert.ok(unknown.includes('only the outline is drawn'))
	await settle(noHeight.page)
	await noHeight.page.screenshot({ path: `${shots}${name}-missing-height.png` })
	const stale = await open(context, '#b=rigis2022-0')
	assert.ok(await stale.page.getByText('not in the current data').isVisible())
	await stale.page.screenshot({ path: `${shots}${name}-stale-link.png` })
	await stale.page.getByRole('button', { name: 'Dismiss' }).click()
	const roof = await roofPoint(stale.page, TOWER)
	await (touch ? stale.page.touchscreen.tap(roof.x, roof.y) : stale.page.mouse.click(roof.x, roof.y))
	await details(stale.page).waitFor()

	for (const p of [problems, linked.problems, noHeight.problems, stale.problems]) assert.deepEqual(p, [])
	await context.close()
	console.log(`${name}: passed`)
}

await exercise('desktop', { viewport: { width: 1440, height: 900 } })
await exercise('phone', { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, deviceScaleFactor: 2 })

// Performance: first load, warm reload, and an orbit that waits for the GPU each frame.
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const { page } = await open(context)
const ready = () => page.evaluate(() => Math.round(performance.getEntriesByName('openpvd-ready')[0].startTime))
report.first_usable_frame_ms = { first: await ready() }
await page.reload()
await page.waitForFunction(() => performance.getEntriesByName('openpvd-ready').length > 0)
report.first_usable_frame_ms.warm_reload = await ready()
report.orbit_1440x900 = await page.evaluate(async () => {
	const { renderer, camera, controls, scene } = window.openpvd
	const gl = renderer.getContext()
	const info = gl.getExtension('WEBGL_debug_renderer_info')
	const pixel = new Uint8Array(4)
	const times = []
	let last = performance.now()
	for (let i = 0; i < 90; i++) {
		await new Promise(requestAnimationFrame)
		camera.position.sub(controls.target).applyAxisAngle(camera.up, 0.02).add(controls.target)
		camera.lookAt(controls.target)
		renderer.render(scene, camera)
		gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel)
		const now = performance.now()
		times.push(now - last)
		last = now
	}
	const sorted = times.slice(5).sort((a, b) => a - b)
	return {
		gpu: gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER),
		median_fps: Math.round(1000 / sorted[Math.floor(sorted.length / 2)]),
		p95_frame_ms: Math.round(sorted[Math.floor(sorted.length * 0.95)]),
		draw_calls: renderer.info.render.calls,
		triangles: renderer.info.render.triangles,
	}
})

const dist = new URL('./dist/', import.meta.url).pathname
const files = readdirSync(dist, { recursive: true, withFileTypes: true }).filter((f) => f.isFile())
const loaded = files.filter((f) => !['context.geojson', 'quality.json'].includes(f.name)).map((f) => readFileSync(`${f.parentPath}/${f.name}`))
report.transfer_mb = {
	raw: +(loaded.reduce((n, b) => n + b.length, 0) / 1e6).toFixed(2),
	gzip: +(loaded.reduce((n, b) => n + gzipSync(b).length, 0) / 1e6).toFixed(2),
}

// Same-camera close-ups of the reviewed buildings, without the interface.
await page.addStyleTag({ content: '.card, .credits { visibility: hidden }' })
for (const id of REVIEW) {
	await page.evaluate((id) => {
		window.openpvd.home()
		window.openpvd.focus(id)
	}, id)
	for (const [button, suffix] of [['LiDAR roofs', 'mesh'], ['Simple blocks', 'block']]) {
		await page.locator('button', { hasText: button }).dispatchEvent('click')
		await settle(page)
		await page.screenshot({ path: `${shots}review/${id}-${suffix}.jpg`, quality: 85, type: 'jpeg', clip: { x: 270, y: 75, width: 900, height: 750 } })
	}
}
await browser.close()
writeFileSync(`${reports}downtown-browser.json`, `${JSON.stringify(report, null, 1)}\n`)
console.log(report)
