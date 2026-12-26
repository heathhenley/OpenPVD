import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { LineMaterial } from 'three/addons/lines/LineMaterial.js'
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js'
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { type BuildingIndex, DATA_URL, type Feature, getHeights, type Manifest } from './data'
import { Markers, type Mark } from './markers'
import { Materials } from './materials'
import { getPlaces, getStops } from './records'
import { Sky, type SkyName } from './sky'
import { Terrain } from './terrain'
import type { Theme } from './themes'
import { type Buildings, type Part, type Tile, Tiles } from './tiles'
import { Walker } from './walk'

export const COLORS = {
	native_mesh: '#5f9a93',
	extrusion: '#d3a13b',
	outline_only: '#7b3f98',
	selected: '#f4511e',
} as const

export interface ViewOptions {
	/** Textured city with a sky, or the plain model for judging geometry. */
	look: 'real' | 'model'
	sky: SkyName
	shape: 'mesh' | 'block'
	/** Stand house walls inside the roof edge instead of under it. */
	insetWalls: boolean
	outlines: boolean
	/** On the plain model: where each building's shape comes from, or a map of public records. */
	colors: 'source' | Theme | null
	stops: boolean
	places: boolean
}

const TAP_TOLERANCE_PX = 6
/** A dot this far behind the wall under the pointer still counts, since dots float above roofs. */
const MARKER_DEPTH_M = 15
const EDGE_ANGLE_DEGREES = 30
const FOCUS_MIN_RISE = 0.85
const WALK_SHADOW_M = 170
const WALK_SHADOW_STEP_M = 25
const STREET_NAME_REACH_M = 18
const HIGHWAY = /^(I-|Route )\d+$/
const WALK_REACH_M = 700
const TWIG_REACH_M = 120
const VIEW_REACH_M = 1100
/** From farther out than this the light city is all anyone can see. */
const DETAIL_FROM_M = 3200
/** Someone who has moved this far from downtown starts walking where they look. */
const ELSEWHERE_M = 700
const VIEW_SHADOW_M = [350, 1600] as const
const SLOW_FRAME_MS = 45
const SLOW_FRAMES = 12
const LEAST_PIXEL_RATIO = 0.6

function surface(color: string, offset = 0, more: THREE.MeshStandardMaterialParameters = {}): THREE.MeshStandardMaterial {
	return new THREE.MeshStandardMaterial({
		...more,
		color,
		roughness: 1,
		polygonOffset: offset !== 0,
		polygonOffsetFactor: offset,
		polygonOffsetUnits: offset,
	})
}

export class CityScene {
	onPick: (id: string | null) => void = () => {}
	onMark: (mark: Mark) => void = () => {}
	onStreet: (name: string | null) => void = () => {}
	readonly renderer: THREE.WebGLRenderer
	readonly camera = new THREE.PerspectiveCamera(38, 1, 5, 20000)
	readonly controls: OrbitControls

	readonly scene = new THREE.Scene()
	private readonly plain = surface('#f0ede6')
	private readonly plainWater = surface('#83a6b6', 1)
	private readonly bySource = {
		native_mesh: surface(COLORS.native_mesh),
		extrusion: surface(COLORS.extrusion),
		outline_only: surface(COLORS.outline_only, -3),
	}
	// Distant buildings share corners between walls and roof, so their shading comes from the surface itself.
	private readonly plainDistant = surface('#f0ede6', 0, { flatShading: true })
	private readonly sourceDistant = surface(COLORS.native_mesh, 0, { flatShading: true })
	private readonly themed = surface('#ffffff', 0, { vertexColors: true })
	private readonly themedDistant = surface('#ffffff', 0, { vertexColors: true, flatShading: true })
	/** Drawn over the chosen building, whether it is close or far. */
	private readonly tintedPick = surface(COLORS.selected, -2, { transparent: true, opacity: 0.55, flatShading: true })
	private readonly solidPick = surface(COLORS.selected, -2, { flatShading: true })
	private highlight?: THREE.Mesh
	private readonly distant = new Map<string, Buildings>()
	private readonly outlineMaterial = new LineMaterial({
		// Drawn over the buildings, so the alignment stays visible behind walls.
		color: '#0b4f8a',
		linewidth: 1.6,
		depthTest: false,
		transparent: true,
		opacity: 0.9,
	})
	private readonly outlines = new Map<string, LineSegments2>()
	readonly sky: Sky
	readonly walker: Walker
	private readonly markers: Markers
	tiles!: Tiles
	private readonly realOnly = new THREE.Group()
	private water?: Buildings
	private decks?: Buildings
	/** How far the view's target floats above the ground, kept while panning over hills. */
	private targetRise = 0
	private options?: ViewOptions
	private last = 0
	private flowing = false
	private slow = 0
	private street: string | null = null
	private shadowAt = new THREE.Vector3(Infinity, 0, 0)
	private shadowReach = WALK_SHADOW_M
	private selected: string | null = null
	private frame = 0
	private readonly observer: ResizeObserver
	private readonly events = new AbortController()

	private constructor(
		private readonly host: HTMLElement,
		private readonly manifest: Manifest,
		readonly index: BuildingIndex,
		readonly terrain: Terrain,
		private readonly lite: boolean,
	) {
		this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' })
		this.renderer.setPixelRatio(Math.min(devicePixelRatio, lite ? 1.5 : 2))
		this.renderer.shadowMap.enabled = true
		this.renderer.shadowMap.autoUpdate = false
		this.renderer.domElement.setAttribute('aria-label', 'Interactive 3D model of Providence')
		host.append(this.renderer.domElement)

		this.controls = new OrbitControls(this.camera, this.renderer.domElement)
		this.controls.maxPolarAngle = Math.PI / 2 - 0.03
		this.controls.minDistance = 40
		this.controls.maxDistance = 9000
		this.controls.screenSpacePanning = false
		this.controls.enableDamping = true
		this.controls.dampingFactor = 0.12
		this.controls.addEventListener('change', this.invalidate)

		this.sky = new Sky(this.scene, this.renderer, lite, this.relight)
		this.walker = new Walker(this.camera, this.renderer.domElement, terrain, this.invalidate)
		this.markers = new Markers(terrain)
		this.scene.add(this.markers.group)
		this.addSetting()
		this.listenForTaps()
		this.observer = new ResizeObserver(this.resize)
		this.observer.observe(host)
		this.resize()
	}

	static async create(
		host: HTMLElement,
		manifest: Manifest,
		index: BuildingIndex,
		onProgress: (fraction: number) => void,
	): Promise<CityScene> {
		// Phones get half-size textures, a coarser ground and fewer tiles at once.
		const lite = matchMedia('(pointer: coarse)').matches || Math.min(screen.width, screen.height) < 600
		const [heights, overview] = await Promise.all([
			getHeights('ground.bin'),
			new GLTFLoader().loadAsync(`${DATA_URL}overview.glb`, (e) =>
				onProgress(Math.min(1, e.loaded / manifest.assets['overview.glb'].bytes)),
			),
		])
		const city = new CityScene(host, manifest, index, new Terrain(manifest, heights), lite)
		try {
			city.materials = await Materials.load(manifest, index, city.renderer, lite, city.sky)
			city.tiles = new Tiles(manifest, index, city.terrain, city.materials, lite, city.tileChanged)
			city.addOverview([...overview.scene.children])
			city.home()
		} catch (error) {
			city.dispose()
			throw error
		}
		return city
	}

	private materials!: Materials

	private addSetting() {
		const { sun } = this.sky
		sun.castShadow = true
		sun.shadow.mapSize.setScalar(this.lite ? 2048 : 4096)
		sun.shadow.bias = -0.0003
		this.scene.add(this.realOnly)
	}

	/** The light city, and the water and bridges, which look the same at every distance. */
	private addOverview(nodes: THREE.Object3D[]) {
		for (const node of nodes) {
			const mesh = node as Buildings
			const id = mesh.userData.id as string
			mesh.receiveShadow = true
			if (id === 'water') this.water = mesh
			else if (id === 'banks') mesh.material = this.materials.banks
			else if (id === 'decks') {
				this.decks = mesh
				mesh.material = this.materials.deck
				mesh.castShadow = true
			} else {
				mesh.castShadow = true
				this.distant.set(id, mesh)
			}
			this.scene.add(mesh)
		}
		const ground = new THREE.Mesh(this.terrain.wideGeometry(), this.materials.wideGround)
		ground.receiveShadow = true
		ground.renderOrder = 1
		// Beyond the data a plain surface fades into the haze, so the model does not float.
		const beyond = new THREE.Mesh(new THREE.CircleGeometry(19000, 48), surface('#5f615b', 6))
		beyond.rotation.x = -Math.PI / 2
		beyond.position.y = -3
		this.scene.add(ground)
		this.realOnly.add(beyond)
	}

	private readonly tileChanged = (tile: Tile, shown: boolean) => {
		const distant = this.distant.get(tile.key)
		if (distant) distant.visible = !shown
		if (shown) {
			this.scene.add(tile.group)
			if (tile.outlines) this.addOutlines(tile)
			this.dress(tile)
		} else {
			this.scene.remove(tile.group)
			this.outlines.get(tile.key)?.geometry.dispose()
			this.outlines.delete(tile.key)
		}
		if (this.selected && this.index.place(this.selected)?.[0] === tile.key) this.mark()
		// The finer ground can sit a little higher or lower, which should not nudge the view.
		this.keepRise()
		this.renderer.shadowMap.needsUpdate = true
		this.invalidate()
	}

	/** Point the sun and choose how much ground its shadows cover. */
	private readonly relight = () => {
		const walking = this.walker?.active
		const center = walking ? this.camera.position.clone() : this.controls.target.clone()
		this.shadowAt.copy(center)
		this.shadowReach = walking
			? WALK_SHADOW_M
			: THREE.MathUtils.clamp(this.camera.position.distanceTo(center) * 1.1, ...VIEW_SHADOW_M)
		this.sky.aim(center, this.shadowReach)
		this.invalidate()
	}

	/** Move the shadows once the view has outgrown them. */
	private keepLit() {
		const walking = this.walker.active
		const at = walking ? this.camera.position : this.controls.target
		const moved = Math.hypot(at.x - this.shadowAt.x, at.z - this.shadowAt.z)
		const fit = THREE.MathUtils.clamp(this.camera.position.distanceTo(at) * 1.1, ...VIEW_SHADOW_M) / this.shadowReach
		if (walking ? moved > WALK_SHADOW_STEP_M : moved > this.shadowReach * 0.25 || fit > 1.3 || fit < 0.6) this.relight()
	}

	/** Thin lines that make the plain model readable, built when it is first shown. */
	private addEdges(tile: Tile, shape: 'mesh' | 'inset' | 'block') {
		const source = shape === 'block' ? [tile.block] : [shape === 'inset' ? tile.inset : tile.native_mesh, tile.extrusion]
		const lines = source.flatMap((mesh) => {
			if (!mesh) return []
			const edges = new THREE.EdgesGeometry(mesh.geometry, EDGE_ANGLE_DEGREES)
			return [...(edges.getAttribute('position').array as Float32Array)]
		})
		const edges = new THREE.LineSegments(
			new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(lines, 3)),
			new THREE.LineBasicMaterial({ color: '#5b5140', transparent: true, opacity: 0.28 }),
		)
		edges.raycast = () => {}
		tile.group.add(edges)
		return edges
	}

	private addOutlines(tile: Tile) {
		const { geometry } = tile.outlines!
		const { position } = geometry.attributes
		const index = geometry.index!
		const segments = new Float32Array(index.count * 3)
		for (let i = 0; i < index.count; i++) {
			const v = index.getX(i)
			segments.set([position.getX(v), position.getY(v), position.getZ(v)], i * 3)
		}
		const outlines = new LineSegments2(new LineSegmentsGeometry().setPositions(segments), this.outlineMaterial)
		outlines.renderOrder = 2
		outlines.raycast = () => {}
		tile.outlines!.visible = false
		tile.group.add(outlines)
		this.outlines.set(tile.key, outlines)
	}

	apply(options: ViewOptions) {
		const real = options.look === 'real'
		const before = this.options
		this.options = options
		this.realOnly.visible = real
		this.materials.setPlain(!real)
		if (this.water) this.water.material = real ? this.materials.water : this.plainWater
		if (this.decks) this.decks.material = real ? this.materials.deck : this.plain
		const { colors } = options
		for (const [key, mesh] of this.distant) {
			mesh.material = real ? this.materials.distant : colors === 'source' ? this.sourceDistant : colors ? this.themedDistant : this.plainDistant
			this.paint(mesh, key, real || colors === 'source' ? null : colors)
		}
		this.markers.show('stops', options.stops)
		this.markers.show('places', options.places)
		for (const tile of this.tiles.loaded.values()) this.dress(tile)
		this.mark()
		const sky = real ? options.sky : null
		if (!before || sky !== (before.look === 'real' ? before.sky : null)) this.sky.set(sky)
		this.renderer.shadowMap.needsUpdate = true
		this.invalidate()
	}

	private redress(tile: Tile) {
		this.dress(tile)
		this.mark()
		this.renderer.shadowMap.needsUpdate = true
		this.invalidate()
	}

	/** Show a tile the way the current options ask for. */
	private dress(tile: Tile) {
		if (!this.options) return
		const { look, shape, insetWalls, outlines, colors } = this.options
		const theme = colors === 'source' ? null : colors
		const real = look === 'real'
		const blocks = !real && shape === 'block'
		// The source's walls stay in view until the moved ones arrive.
		if (insetWalls) void this.tiles.moveWalls(tile).then((arrived) => arrived && this.redress(tile))
		const inset = insetWalls && !!tile.inset
		for (const kind of ['native_mesh', 'inset', 'extrusion'] as const) {
			const mesh = tile[kind]
			if (!mesh) continue
			mesh.visible = !blocks && (kind === 'extrusion' || inset === (kind === 'inset'))
			mesh.material = real ? tile.facades : theme ? this.themed : colors ? this.bySource[kind === 'extrusion' ? kind : 'native_mesh'] : this.plain
			if (theme && !real) this.paint(mesh, tile.key, theme)
		}
		if (tile.block) {
			tile.block.visible = blocks
			tile.block.material = theme ? this.themed : colors ? this.bySource.extrusion : this.plain
			if (theme && blocks) this.paint(tile.block, tile.key, theme)
		}
		if (tile.outline_only) tile.outline_only.material = this.bySource.outline_only
		tile.furniture.visible = real
		const shown = blocks ? 'block' : inset ? 'inset' : 'mesh'
		if (!real) tile.edges[shown] ??= this.addEdges(tile, shown)
		for (const kind of ['mesh', 'inset', 'block'] as const) if (tile.edges[kind]) tile.edges[kind].visible = !real && kind === shown
		const lines = this.outlines.get(tile.key)
		if (lines) lines.visible = !real && outlines
	}

	/** Give every building in a mesh its color on a map, or its own colors back. */
	private paint(mesh: Buildings, key: string, theme: Theme | null) {
		const { geometry, userData } = mesh
		if ((userData.theme ?? null) === theme) return
		userData.theme = theme
		// The distant city already has wall colors, which return with the realistic look.
		userData.walls ??= geometry.getAttribute('color') ?? null
		if (!theme) {
			if (userData.walls) geometry.setAttribute('color', userData.walls)
			return
		}
		const corners = geometry.index!
		const map: THREE.BufferAttribute = (userData.map ??= new THREE.BufferAttribute(new Uint8Array(geometry.getAttribute('position').count * 3), 3, true))
		const color = new THREE.Color()
		for (const [number, start, count] of userData.parts as Part[]) {
			color.set(theme.color(key, number))
			for (let i = start; i < start + count; i++) map.setXYZ(corners.getX(i), color.r, color.g, color.b)
		}
		map.needsUpdate = true
		geometry.setAttribute('color', map)
	}

	/** Load a set of markers once, before the options that show it are applied. */
	async loadMarkers(kind: Mark['kind']) {
		const marks: Mark[] = kind === 'stops' ? (await getStops()).map((at) => ({ kind: 'stops', at })) : (await getPlaces()).map((at) => ({ kind: 'places', at }))
		if (!this.markers.has(kind)) this.markers.add(marks)
	}

	select(id: string | null) {
		this.selected = id
		this.mark()
		this.invalidate()
	}

	/** Meshes that can hold a building, as they are drawn now. */
	private shown(key: string): Buildings[] {
		const tile = this.tiles.loaded.get(key)
		const all = tile ? [tile.native_mesh, tile.inset, tile.extrusion, tile.block, tile.outline_only] : [this.distant.get(key)]
		return all.filter((m) => m?.visible) as Buildings[]
	}

	/** Cover the chosen building with the highlight color. */
	private mark() {
		if (this.highlight) this.scene.remove(this.highlight)
		this.highlight = undefined
		const place = this.selected && this.index.place(this.selected)
		if (!place) return
		for (const mesh of this.shown(place[0])) {
			const part = (mesh.userData.parts as Part[]).find(([number]) => number === place[1])
			if (!part) continue
			// The same corners as the whole tile, drawn only for this building.
			const geometry = new THREE.BufferGeometry()
			geometry.setAttribute('position', mesh.geometry.getAttribute('position'))
			geometry.setIndex(mesh.geometry.index)
			geometry.setDrawRange(part[1], part[2])
			this.highlight = new THREE.Mesh(geometry, this.options?.look === 'model' ? this.solidPick : this.tintedPick)
			this.highlight.applyMatrix4(mesh.matrixWorld)
			this.highlight.frustumCulled = false
			this.highlight.raycast = () => {}
			this.scene.add(this.highlight)
			return
		}
	}

	/** Stand on the street: beside a building when one is given, otherwise downtown or where the view has moved to. */
	async walk(feature: Feature | null) {
		let [x, z] = this.manifest.walk.start
		let [lookX, lookZ] = this.manifest.walk.look_at
		const { target } = this.controls
		const [homeX, , homeZ] = this.manifest.camera.target
		const elsewhere = Math.hypot(target.x - homeX, target.z - homeZ) > ELSEWHERE_M && this.index.has(this.tiles.key(target.x, target.z))
		if (feature) {
			const [low, high] = feature.bounds
			;[lookX, lookZ] = [(low[0] + high[0]) / 2, (low[2] + high[2]) / 2]
		} else if (elsewhere) [lookX, lookZ] = [target.x, target.z]
		const free = !feature && !elsewhere
		await this.tiles.need(free ? this.tiles.key(x, z) : this.tiles.key(lookX, lookZ))
		if (!free) {
			// Far enough back to see the front, on the nearest named street.
			const street = this.nearestStreet(lookX, lookZ, true)
			;[x, z] = street.point
			await this.tiles.need(this.tiles.key(x, z))
			// Without a building to face, look along the street.
			if (!feature) [lookX, lookZ] = [x + street.along[0], z + street.along[1]]
		}
		this.controls.enabled = false
		this.walker.enter(x, z, lookX, lookZ)
		this.setLens(true)
		this.relight()
		this.nameStreet()
	}

	private stopWalking() {
		if (!this.walker.active) return
		this.walker.leave()
		this.controls.enabled = true
		this.setLens(false)
		this.relight()
	}

	private setLens(walking: boolean) {
		const { camera } = this
		// Tall screens need a wider lens to show both sides of a street.
		camera.fov = walking ? (camera.aspect < 1 ? 74 : 58) : 38
		camera.near = walking ? 0.25 : 5
		camera.far = walking ? 6000 : 20000
		camera.updateProjectionMatrix()
	}

	/** With `open`, only places to start a walk: not on a highway, on or under a bridge, or inside an obstacle. */
	private nearestStreet(x: number, z: number, open = false) {
		let best = { name: null as string | null, distance: Infinity, point: [x, z] as [number, number], along: [1, 0] }
		// A tile lists the streets just past its edge too, so its own list is enough to name where someone stands.
		const own = this.tiles.loaded.get(this.tiles.key(x, z))
		for (const tile of open ? this.tiles.loaded.values() : own ? [own] : []) {
			for (const [name, line] of tile.streets) {
				if (open && HIGHWAY.test(name)) continue
				for (let i = 1; i < line.length; i++) {
					const [[ax, az], [bx, bz]] = [line[i - 1], line[i]]
					const [dx, dz] = [bx - ax, bz - az]
					const t = THREE.MathUtils.clamp(((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz || 1), 0, 1)
					const point: [number, number] = [ax + dx * t, az + dz * t]
					const distance = Math.hypot(x - point[0], z - point[1])
					if (distance >= best.distance) continue
					if (open && (this.terrain.isBlocked(...point) || this.terrain.floor(...point) !== this.terrain.ground(...point))) continue
					best = { name, distance, point, along: [dx, dz] }
				}
			}
		}
		return best
	}

	private nameStreet() {
		const { x, z } = this.camera.position
		const { name, distance } = this.nearestStreet(x, z)
		const next = distance < STREET_NAME_REACH_M ? name : null
		if (next === this.street) return
		this.street = next
		this.onStreet(next)
	}

	home() {
		const { position, target } = this.manifest.camera
		const center = new THREE.Vector3(...target)
		// Portrait screens see less width, so step back along the same line of sight.
		const back = Math.max(1, 0.85 / this.camera.aspect)
		this.place(new THREE.Vector3(...position).sub(center).multiplyScalar(back).add(center), center)
	}

	/** Move closer to one building from the current side, high enough to see over its neighbors. */
	focus(feature: Feature) {
		this.stopWalking()
		const [low, high] = feature.bounds.map((v) => new THREE.Vector3(...v))
		const radius = Math.max(low.distanceTo(high) / 2, 25)
		const direction = this.camera.position.clone().sub(this.controls.target).normalize()
		direction.setY(Math.max(direction.y, FOCUS_MIN_RISE)).normalize()
		const halfView = THREE.MathUtils.degToRad(this.camera.fov / 2)
		const distance = (radius * 1.4) / Math.tan(halfView) / Math.min(1, this.camera.aspect)
		const center = low.add(high).multiplyScalar(0.5)
		if (this.camera.aspect < 1) {
			// On phones the details sheet covers the lower half, so aim below the building to lift it.
			const side = new THREE.Vector3().crossVectors(this.camera.up, direction).normalize()
			const screenUp = new THREE.Vector3().crossVectors(direction, side)
			center.addScaledVector(screenUp, -distance * Math.tan(halfView) * 0.45)
		}
		this.place(direction.multiplyScalar(distance).add(center), center)
	}

	private place(position: THREE.Vector3, target: THREE.Vector3) {
		this.stopWalking()
		// Updating without damping spends any momentum left from a drag, which would shift the new pose.
		this.controls.enableDamping = false
		this.controls.update()
		this.camera.position.copy(position)
		this.controls.target.copy(target)
		this.controls.update()
		this.controls.enableDamping = true
		this.keepRise()
		this.invalidate()
	}

	private keepRise() {
		const { target } = this.controls
		this.targetRise = target.y - this.terrain.ground(target.x, target.z)
	}

	/** Ride over the hills while panning, and stay above them. */
	private hugGround() {
		const { target } = this.controls
		const lift = this.terrain.ground(target.x, target.z) + this.targetRise - target.y
		target.y += lift
		this.camera.position.y += lift
		const { x, y, z } = this.camera.position
		this.camera.position.y = Math.max(y, this.terrain.ground(x, z) + 8)
	}

	/** Ask for detail where the viewer is. */
	private loadAround() {
		if (this.walker.active) return this.tiles.follow(this.camera.position.x, this.camera.position.z, WALK_REACH_M, TWIG_REACH_M)
		const { target } = this.controls
		const distance = this.camera.position.distanceTo(target)
		if (distance < DETAIL_FROM_M) this.tiles.follow(target.x, target.z, VIEW_REACH_M, distance < 400 ? TWIG_REACH_M : -1)
	}

	private listenForTaps() {
		const canvas = this.renderer.domElement
		const { signal } = this.events
		let start: { x: number; y: number; id: number } | null = null
		canvas.addEventListener(
			'pointerdown',
			(e) => {
				// A second finger means a pinch, which must never select.
				start = e.isPrimary && e.button === 0 ? { x: e.clientX, y: e.clientY, id: e.pointerId } : null
			},
			{ signal },
		)
		canvas.addEventListener(
			'pointerup',
			(e) => {
				const tap = start?.id === e.pointerId && Math.hypot(e.clientX - start.x, e.clientY - start.y) <= TAP_TOLERANCE_PX
				start = null
				if (!tap) return
				const mark = this.pickMark(e.clientX, e.clientY)
				if (mark) this.onMark(mark)
				else this.onPick(this.pick(e.clientX, e.clientY))
			},
			{ signal },
		)
	}

	private pickMark(clientX: number, clientY: number): Mark | null {
		const { left, top, width, height } = this.renderer.domElement.getBoundingClientRect()
		const limit = (this.hit(clientX, clientY)?.distance ?? Infinity) + MARKER_DEPTH_M
		return this.markers.pick(clientX - left, clientY - top, width, height, this.camera, limit)
	}

	private pick(clientX: number, clientY: number): string | null {
		const hit = this.hit(clientX, clientY)
		return hit && this.index.id(hit.key, hit.number)
	}

	/** The nearest building under a point on the screen. */
	private hit(clientX: number, clientY: number) {
		const rect = this.renderer.domElement.getBoundingClientRect()
		const pointer = new THREE.Vector2(
			((clientX - rect.left) / rect.width) * 2 - 1,
			-((clientY - rect.top) / rect.height) * 2 + 1,
		)
		const ray = new THREE.Raycaster()
		ray.setFromCamera(pointer, this.camera)
		const targets = new Map<THREE.Object3D, string>()
		for (const key of this.index.keys) for (const mesh of this.shown(key)) targets.set(mesh, key)
		const hit = ray.intersectObjects([...targets.keys()], false)[0]
		if (!hit) return null
		const corner = hit.faceIndex! * 3
		const part = (hit.object.userData.parts as Part[]).find(([, start, count]) => corner >= start && corner < start + count)
		return part ? { key: targets.get(hit.object)!, number: part[0], distance: hit.distance } : null
	}

	private readonly resize = () => {
		const { clientWidth: width, clientHeight: height } = this.host
		if (!width || !height) return
		this.camera.aspect = width / height
		this.setLens(this.walker.active)
		this.renderer.setSize(width, height)
		this.draw(0)
	}

	private draw(dt: number) {
		if (this.walker.active) {
			this.walker.update(dt)
			this.nameStreet()
		} else {
			this.controls.update()
			if (this.tiles) this.hugGround()
		}
		if (this.tiles) {
			this.keepLit()
			this.loadAround()
		}
		const { x, z } = this.camera.position
		this.materials?.tick(dt)
		this.sky.update(this.camera, dt, this.terrain.ground(x, z))
		this.renderer.render(this.scene, this.camera)
	}

	/** Trade sharpness for smoothness when a run of frames takes too long. */
	private keepPace(flowing: boolean, elapsed: number) {
		// The first frame after a pause measures the pause.
		this.slow = flowing && this.flowing && elapsed > SLOW_FRAME_MS ? this.slow + 1 : 0
		this.flowing = flowing
		const ratio = this.renderer.getPixelRatio()
		if (this.slow < SLOW_FRAMES || ratio <= LEAST_PIXEL_RATIO) return
		this.slow = 0
		this.renderer.setPixelRatio(Math.max(LEAST_PIXEL_RATIO, ratio * 0.75))
	}

	/** Draw one frame, and more while something moves: damping, a walker, or rain around one. */
	private readonly invalidate = () => {
		this.frame ||= requestAnimationFrame((now) => {
			this.frame = 0
			const elapsed = now - this.last
			this.last = now
			this.draw(Math.min(elapsed / 1000, 0.1))
			const flowing = this.walker.moving || (this.walker.active && this.sky.falling)
			this.keepPace(flowing, elapsed)
			if (flowing) this.invalidate()
		})
	}

	dispose() {
		cancelAnimationFrame(this.frame)
		this.events.abort()
		this.observer.disconnect()
		this.controls.dispose()
		this.walker.dispose()
		this.tiles?.dispose()
		this.markers.dispose()
		this.sky.dispose()
		this.renderer.dispose()
		this.renderer.domElement.remove()
	}
}
