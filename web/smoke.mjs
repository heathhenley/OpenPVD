// Drives the built app in Chrome: node smoke.mjs [url]. Writes reports/providence-browser.json and screenshots.
// Set CHROME to a Chrome or Chromium binary; otherwise the installed Google Chrome is used.
import assert from 'node:assert/strict'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import { gzipSync } from 'node:zlib'
import { chromium } from 'playwright-core'

const url = process.argv[2] ?? 'http://127.0.0.1:4173/'
const reports = new URL('../reports/', import.meta.url).pathname
const shots = `${reports}screenshots/`
mkdirSync(shots, { recursive: true })

const TOWER = 'rigis2022-5351'
const NO_HEIGHT = 'rigis2022-461446'
// A house in Elmwood, 2.7 km from the starting view.
const HOUSE = 'rigis2022-261558'
const REVIEW = [
	5351, 297893, 297891, 297889, 297878, 297815, 297912, 297716, 297690, 24920, 24878, 297850, 297825, 297899,
].map((n) => `rigis2022-${n}`)

// Weather is live in the app and fixed here, so runs do not depend on the network or the day.
const WEATHER = {
	properties: {
		timestamp: null,
		temperature: { value: 5 },
		windSpeed: { value: 20, unitCode: 'wmoUnit:km_h-1' },
		windDirection: { value: 230 },
	},
}

const browser = await chromium.launch({
	...(process.env.CHROME ? { executablePath: process.env.CHROME } : { channel: 'chrome' }),
	args: ['--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
})
const report = { machine: `${os.cpus()[0].model}, ${os.cpus().length} threads, ${os.platform()}`, browser: `Chrome ${browser.version()}` }

async function open(context, hash = '', textDescription = 'Clear') {
	context.setDefaultTimeout(120000)
	const page = await context.newPage()
	const problems = []
	page.on('pageerror', (e) => problems.push(e.message))
	page.on('request', (r) => {
		if (r.url().startsWith('https://api.weather.gov/stations/KPVD/')) return
		if (!r.url().startsWith(new URL(url).origin) && !/^(data|blob):/.test(r.url())) problems.push(`external request ${r.url()}`)
	})
	await page.route('https://api.weather.gov/**', (route) => {
		const timestamp = new Date(Date.now() - 600000).toISOString()
		return route.fulfill({ json: { properties: { ...WEATHER.properties, timestamp, textDescription } } })
	})
	// Software rendering can block the page past the app's five second limit for weather.
	await page.route('https://api.open-meteo.com/**', (route) => route.abort())
	await page.addInitScript(() => {
		const set = window.setTimeout
		window.setTimeout = (f, ms, ...rest) => set(f, ms === 5000 ? 60000 : ms, ...rest)
	})
	await page.goto(url + hash)
	await page.waitForFunction(() => performance.getEntriesByName('openpvd-ready').length > 0, null, { timeout: 120000 })
	await sharpness(page, DRAFT)
	await loaded(page)
	return { page, problems }
}

/** Interactions run on a coarse picture, because software rendering takes seconds for a full one. */
const DRAFT = 0.3
const sharpness = (page, ratio) => page.evaluate((ratio) => {
	window.openpvd.renderer.setPixelRatio(ratio)
	window.openpvd.renderer.render(window.openpvd.scene, window.openpvd.camera)
}, ratio)

/** Wait until every tile the view asks for is in place. */
const loaded = async (page) => {
	await page.waitForTimeout(1000)
	await page.waitForFunction(() => window.openpvd.tiles.loaded.size > 0 && window.openpvd.tiles.loading.size === 0, null, { timeout: 300000, polling: 500 })
}

const pose = (page) => page.evaluate(() => window.openpvd.camera.position.toArray().map((v) => Math.round(v * 10) / 10))
const settle = (page) => page.waitForTimeout(2500)
const details = (page) => page.locator('.details')

/** Screen point near the top of a building, where a click should hit it. */
const roofPoint = (page, id) =>
	page.evaluate(async (id) => {
		const { camera, index, renderer } = window.openpvd
		const [low, high] = (await index.feature(id)).bounds
		const point = camera.position.clone().set((low[0] + high[0]) / 2, low[1] + (high[1] - low[1]) * 0.8, (low[2] + high[2]) / 2).project(camera)
		const box = renderer.domElement.getBoundingClientRect()
		return { x: ((point.x + 1) / 2) * box.width, y: ((1 - point.y) / 2) * box.height }
	}, id)

/** Screen point on open ground or water, clear of buildings and panels. */
const emptyPoint = (page) =>
	page.evaluate(() => {
		const { renderer } = window.openpvd
		for (let y = innerHeight * 0.3; y < innerHeight; y += 15) {
			for (let x = innerWidth * 0.3; x < innerWidth; x += 15) {
				if (document.elementFromPoint(x, y) === renderer.domElement && !window.openpvd.pick(x, y)) return { x, y }
			}
		}
	})

/** Walk, look, get stopped by a wall, pick a building and leave. */
async function walkAround(page, cdp, touch, shot, home) {
	await page.getByRole('button', { name: 'Walk around' }).click()
	await page.locator('.street', { hasText: 'Westminster St' }).waitFor()
	await settle(page)
	await shot('walk')
	const eye = () => page.evaluate(() => {
		const { camera, terrain } = window.openpvd
		const { x, y, z } = camera.position
		return { x, z, yaw: camera.rotation.y, height: y - terrain.floor(x, z, y - 1.7), blocked: terrain.isBlocked(x, z) }
	})
	const gone = (a, b) => Math.hypot(a.x - b.x, a.z - b.z)
	const start = await eye()
	assert.ok(Math.abs(start.height - 1.7) < 0.05, 'eyes should be 1.7 m above the ground')

	// Move forward with the keyboard or the thumb stick.
	const stick = touch && (await page.locator('.stick').boundingBox())
	const push = async (ms) => {
		if (touch) {
			const point = { x: stick.x + stick.width / 2, y: stick.y + 8 }
			await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] })
			await page.waitForTimeout(ms)
			await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
		} else {
			await page.keyboard.down('w')
			await page.waitForTimeout(ms)
			await page.keyboard.up('w')
		}
		await settle(page)
	}
	await push(6000)
	const ahead = await eye()
	assert.ok(gone(start, ahead) > 0.3, `walking should move, went ${gone(start, ahead)} m`)
	await settle(page)
	assert.ok(gone(ahead, await eye()) < 0.05, 'letting go should stop')

	// A long walk straight at a facade ends in front of it.
	const wall = await page.evaluate(() => {
		const { walker, terrain, camera } = window.openpvd
		walker.enter(camera.position.x, camera.position.z, camera.position.x + 60, camera.position.z + 60)
		walker.steer(1, 0)
		for (let i = 0; i < 2000; i++) walker.update(0.05)
		walker.steer(0, 0)
		return terrain.isBlocked(camera.position.x, camera.position.z)
	})
	assert.ok(!wall, 'a walker should never end up inside a building')

	// Dragging looks around, and a tap on a wall names the building.
	await page.getByRole('button', { name: 'Back to the overview' }).click()
	assert.deepEqual(await pose(page), home, 'leaving should restore the overview')
	await page.getByRole('button', { name: 'Walk around' }).click()
	await settle(page)
	const { width, height } = page.viewportSize()
	const from = { x: width * 0.6, y: height * 0.35 }
	const before = await eye()
	if (touch) {
		const send = (type, touchPoints) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints })
		await send('touchStart', [from])
		for (let i = 1; i <= 6; i++) await send('touchMove', [{ x: from.x - i * 12, y: from.y }])
		await send('touchEnd', [])
	} else {
		await page.mouse.move(from.x, from.y)
		await page.mouse.down()
		await page.mouse.move(from.x - 160, from.y, { steps: 6 })
		await page.mouse.up()
	}
	await settle(page)
	const looked = await eye()
	assert.ok(looked.yaw < before.yaw - 0.05, 'dragging left should look right')
	assert.ok(gone(before, looked) < 0.05, 'looking should not move')
	assert.equal(await details(page).count(), 0, 'looking should not select')
	const corner = { x: width * 0.8, y: height * 0.3 }
	await (touch ? page.touchscreen.tap(corner.x, corner.y) : page.mouse.click(corner.x, corner.y))
	await details(page).waitFor()
	await page.keyboard.press('Escape')
	await page.getByRole('button', { name: 'Back to the overview' }).click()
	await settle(page)
}

/** The rest of the city: tiles load on the way, distant buildings answer clicks, and bridges have two levels. */
async function explore(page, shot) {
	const place = (x, z, distance) =>
		page.evaluate(([x, z, distance]) => {
			const city = window.openpvd
			const at = city.camera.position.clone().set(x, city.terrain.ground(x, z), z)
			city.place(at.clone().add({ x: 0, y: distance * 0.6, z: distance * 0.8 }), at)
		}, [x, z, distance])
	const feature = await page.evaluate((id) => window.openpvd.index.feature(id), HOUSE)
	const middle = [0, 2].map((k) => (feature.bounds[0][k] + feature.bounds[1][k]) / 2)

	// A view of the whole city keeps what is loaded. Its light buildings can still be picked.
	await place(...middle, 4000)
	const before = await page.evaluate(() => [...window.openpvd.tiles.loaded.keys()])
	await page.evaluate(async (id) => {
		const [low, high] = (await window.openpvd.index.feature(id)).bounds
		const { camera, controls } = window.openpvd
		controls.target.set((low[0] + high[0]) / 2, high[1], (low[2] + high[2]) / 2)
		camera.position.copy(controls.target).add({ x: 0, y: 4000, z: 10 })
		camera.lookAt(controls.target)
		camera.updateMatrixWorld()
	}, HOUSE)
	const point = await roofPoint(page, HOUSE)
	assert.equal(await page.evaluate(({ x, y }) => window.openpvd.pick(x, y), point), HOUSE, 'a distant building should answer a click')
	assert.ok(!before.includes(await page.evaluate((id) => window.openpvd.index.place(id)[0], HOUSE)), 'and not because its tile was loaded')
	await place(0, 700, 9000)
	await settle(page)
	await shot('city')

	// Coming closer loads the neighborhood, and walking starts there instead of downtown.
	await place(...middle, 350)
	await loaded(page)
	await shot('neighborhood')
	await page.getByRole('button', { name: 'Walk around' }).click()
	await page.locator('.street').waitFor()
	await loaded(page)
	const stands = await page.evaluate(() => window.openpvd.camera.position.toArray())
	assert.ok(Math.hypot(stands[0] - middle[0], stands[2] - middle[1]) < 150, 'walking should start in the neighborhood')
	await shot('neighborhood-walk')

	// Cross from one tile to the next at street level. Nothing may stop or drop the walker at the seam.
	const crossing = await page.evaluate(async () => {
		const { walker, terrain, tiles, camera } = window.openpvd
		const size = 500
		for (const tile of [...tiles.loaded.values()]) {
			const [i, j] = tile.key.split('_').map(Number)
			if (!tiles.loaded.has(`${i + 1}_${j}`)) continue
			const seam = (i + 1) * size
			for (const [, line] of tile.streets) {
				for (let k = 1; k < line.length; k++) {
					const [[ax, az], [bx, bz]] = [line[k - 1], line[k]]
					if ((ax - seam) * (bx - seam) >= 0 || Math.abs(ax - bx) < 25) continue
					const at = (x) => [x, az + ((x - ax) / (bx - ax)) * (bz - az)]
					const [from, to] = [at(seam - 10), at(seam + 10)]
					if (terrain.isBlocked(...from) || terrain.isBlocked(...to) || from[1] < j * size + 20 || from[1] > (j + 1) * size - 20) continue
					walker.enter(...from, ...to)
					walker.steer(1, 0)
					let jump = 0
					for (let n = 0; n < 170; n++) {
						const y = camera.position.y
						walker.update(0.05)
						jump = Math.max(jump, Math.abs(camera.position.y - y))
					}
					walker.steer(0, 0)
					return { crossed: camera.position.x - seam, jump }
				}
			}
		}
	})
	assert.ok(crossing.crossed > 5, `a walker should pass the seam, got ${JSON.stringify(crossing)}`)
	assert.ok(crossing.jump < 0.3, 'the ground should not jump at the seam')
	await page.getByRole('button', { name: 'Back to the overview' }).click()

	// Broad Street crosses Interstate 95 on a bridge: one place, two floors.
	const levels = await page.evaluate(async () => {
		const { terrain, tiles } = window.openpvd
		await tiles.need(tiles.key(64, 3192))
		return [terrain.floor(64, 3192), terrain.floor(64, 3192, terrain.ground(64, 3192))]
	})
	assert.ok(levels[0] - levels[1] > 4, `the bridge should stand above the highway, got ${levels}`)
	await page.getByRole('button', { name: 'Reset view' }).click()
	await loaded(page)
}

async function exercise(name, options) {
	const context = await browser.newContext(options)
	const { page, problems } = await open(context, '', 'Light Rain')
	const touch = !!options.hasTouch
	const { width, height } = options.viewport
	const start = { x: width * 0.55, y: height * 0.4 }
	const cdp = await context.newCDPSession(page)
	const tap = ({ x, y }) => (touch ? page.touchscreen.tap(x, y) : page.mouse.click(x, y))
	const shot = async (suffix, target = page) => {
		await sharpness(target, options.deviceScaleFactor ?? 1)
		await target.screenshot({ path: `${shots}${name}-${suffix}.jpg`, type: 'jpeg', quality: 86, timeout: 120000 })
		await sharpness(target, DRAFT)
	}

	// Live weather reaches the panel and the scene, then a fixed sky replaces it.
	await page.getByText('41°F · Light Rain · NWS KPVD').waitFor({ timeout: 60000 })
	assert.ok(await page.evaluate(() => window.openpvd.sky.falling), 'reported rain should fall')
	await shot('live-rain')
	await page.getByLabel('Sky').selectOption('noon')
	assert.ok(!(await page.evaluate(() => window.openpvd.sky.falling)), 'a clear sky should be dry')
	await settle(page)
	await shot('home')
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
	await details(page).locator('.lots').waitFor()
	await details(page).locator('.model summary').click()
	const text = await details(page).innerText()
	for (const expected of ['111 Westminster', '55 Kennedy Plz', '50 Kennedy Plz', 'Downtown', 'Stone, checked against photos', '110.8 m · 363 ft', 'NAVD88', '2022 LiDAR', 'RIGIS Buildings']) assert.ok(text.includes(expected), expected)
	await shot('selected')
	await page.keyboard.press('Escape')
	await details(page).waitFor({ state: 'detached' })
	assert.ok(!page.url().includes('#'))
	await tap(await roofPoint(page, TOWER))
	await details(page).waitFor()
	await tap(await emptyPoint(page))
	await details(page).waitFor({ state: 'detached' })

	await walkAround(page, cdp, touch, shot, home)
	await explore(page, shot)

	// Comparison and overlays.
	await page.getByRole('button', { name: 'Plain model' }).click()
	await page.getByRole('button', { name: 'Simple blocks' }).click()
	assert.ok(await page.getByText(/[\d,]+ buildings compared/).isVisible())
	assert.deepEqual(await pose(page), home, 'comparison should keep the camera')
	await settle(page)
	await shot('blocks')
	await page.getByRole('button', { name: 'LiDAR roofs' }).click()
	await page.getByLabel('Footprint outlines').check()
	await page.getByLabel('Color by').selectOption('source')
	await settle(page)
	await shot('overlays')
	await page.getByLabel('Color by').selectOption('year')
	await page.getByText('1850 to 1899').waitFor()
	assert.deepEqual(await pose(page), home, 'coloring should keep the camera')
	await settle(page)
	await shot('year-built')

	// Leaving the map brings the real walls back, and a dot opens its own card.
	await page.getByRole('button', { name: 'Realistic' }).click()
	assert.equal(await page.getByLabel('Color by').inputValue(), '')
	await page.getByLabel('Bus stops').check()
	const stop = await page.waitForFunction(() => {
		for (let y = innerHeight * 0.2; y < innerHeight * 0.6; y += 5) {
			for (let x = 5; x < innerWidth; x += 5) {
				if (document.elementFromPoint(x, y) !== window.openpvd.renderer.domElement) continue
				if (window.openpvd.pickMark(x, y)) return { x, y }
			}
		}
	}, null, { polling: 1000 })
	await tap(await stop.jsonValue())
	await page.getByRole('complementary', { name: 'Bus stop' }).waitFor()
	assert.ok(await page.locator('.routes b').count(), 'a stop should list its routes')
	await page.keyboard.press('Escape')
	await page.getByRole('complementary', { name: 'Bus stop' }).waitFor({ state: 'detached' })

	await page.close()

	// Deep links: valid, missing height, and stale.
	const linked = await open(context, `#b=${TOWER}`)
	assert.ok((await details(linked.page).innerText()).includes('111 Westminster'))
	await linked.page.close()
	const house = await open(context, `#b=${HOUSE}`)
	await house.page.getByRole('heading', { name: '232 Adelaide Ave' }).waitFor()
	assert.match(await details(house.page).innerText(), /Year built\s+1894[\s\S]*Elmwood[\s\S]*Ward 9[\s\S]*R-3/)
	await details(house.page).locator('.model summary').click()
	assert.match(await details(house.page).innerText(), /Walls\s+(Wood|Brick)/)
	await details(house.page).locator('.model summary').click()
	await settle(house.page)
	await shot('house', house.page)
	await house.page.close()
	const noHeight = await open(context, `#b=${NO_HEIGHT}`)
	const unknown = await details(noHeight.page).innerText()
	assert.match(unknown, /Height\s+Unknown/)
	assert.ok(unknown.includes('only the outline is drawn'))
	await settle(noHeight.page)
	await shot('missing-height', noHeight.page)
	await noHeight.page.close()
	const stale = await open(context, '#b=rigis2022-0')
	assert.ok(await stale.page.getByText('not in the current data').isVisible())
	await shot('stale-link', stale.page)
	await stale.page.getByRole('button', { name: 'Dismiss' }).click()
	const roof = await roofPoint(stale.page, TOWER)
	await (touch ? stale.page.touchscreen.tap(roof.x, roof.y) : stale.page.mouse.click(roof.x, roof.y))
	await details(stale.page).waitFor()

	for (const p of [problems, linked.problems, house.problems, noHeight.problems, stale.problems]) assert.deepEqual(p, [])
	await context.close()
	console.log(`${name}: passed`)
}

await exercise('desktop', { viewport: { width: 1440, height: 900 } })
await exercise('phone', { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, deviceScaleFactor: 2 })

// Performance: first load, warm reload, and an orbit that waits for the GPU each frame.
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const { page } = await open(context)
await loaded(page)
await sharpness(page, 1)
await page.getByLabel('Sky').selectOption('noon')
const ready = () => page.evaluate(() => Math.round(performance.getEntriesByName('openpvd-ready')[0].startTime))
report.first_usable_frame_ms = { first: await ready() }
await page.reload()
await page.waitForFunction(() => performance.getEntriesByName('openpvd-ready').length > 0, null, { timeout: 120000 })
report.first_usable_frame_ms.warm_reload = await ready()
report.orbit_1440x900 = await page.evaluate(async () => {
	const { renderer, camera, controls, scene } = window.openpvd
	const gl = renderer.getContext()
	const info = gl.getExtension('WEBGL_debug_renderer_info')
	const pixel = new Uint8Array(4)
	const times = []
	let last = performance.now()
	for (let i = 0; i < 15; i++) {
		await new Promise(requestAnimationFrame)
		camera.position.sub(controls.target).applyAxisAngle(camera.up, 0.02).add(controls.target)
		camera.lookAt(controls.target)
		renderer.render(scene, camera)
		gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel)
		const now = performance.now()
		times.push(now - last)
		last = now
	}
	const sorted = times.slice(3).sort((a, b) => a - b)
	return {
		gpu: gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER),
		median_fps: Math.round(1000 / sorted[Math.floor(sorted.length / 2)]),
		p95_frame_ms: Math.round(sorted[Math.floor(sorted.length * 0.95)]),
		draw_calls: renderer.info.render.calls,
		triangles: renderer.info.render.triangles,
	}
})

// What a first visit downloads, before the first view and once its tiles are in.
const dist = new URL('./dist/', import.meta.url).pathname
const names = await page.evaluate(() => performance.getEntriesByType('resource').map((r) => new URL(r.name)).filter((u) => u.origin === location.origin).map((u) => u.pathname))
const files = [...new Set(names)].map((name) => [name, readFileSync(dist + name)])
const megabytes = (tile, size) => +(files.filter(([name]) => name.includes('/tiles/') === tile).reduce((n, [, b]) => n + size(b), 0) / 1e6).toFixed(1)
report.transfer_mb = {
	overview: { raw: megabytes(false, (b) => b.length), gzip: megabytes(false, (b) => gzipSync(b).length) },
	home_view_tiles: { raw: megabytes(true, (b) => b.length), gzip: megabytes(true, (b) => gzipSync(b).length) },
}

// Same-camera close-ups of the reviewed buildings, without the interface.
await page.addStyleTag({ content: '.card, .credits { visibility: hidden }' })
await page.locator('button', { hasText: 'Plain model' }).dispatchEvent('click')
for (const id of REVIEW) {
	await page.evaluate(async (id) => {
		window.openpvd.home()
		window.openpvd.focus(await window.openpvd.index.feature(id))
	}, id)
	for (const [button, suffix] of [['LiDAR roofs', 'mesh'], ['Simple blocks', 'block']]) {
		await page.locator('button', { hasText: button }).dispatchEvent('click')
		await settle(page)
		await page.screenshot({ path: `${shots}review/${id}-${suffix}.jpg`, quality: 85, type: 'jpeg', clip: { x: 270, y: 75, width: 900, height: 750 } })
	}
}
await browser.close()
writeFileSync(`${reports}providence-browser.json`, `${JSON.stringify(report, null, 1)}\n`)
console.log(report)
