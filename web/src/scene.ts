import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { LineMaterial } from 'three/addons/lines/LineMaterial.js'
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js'
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { DATA_URL, type Feature, type GeometryKind, getJson, type Manifest } from './data'
import { Materials } from './materials'
import { Sky, type SkyName } from './sky'
import { Terrain } from './terrain'
import { placeLamps, plantTrees, type TreeData } from './street-furniture'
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
	outlines: boolean
	colorBySource: boolean
}

const TAP_TOLERANCE_PX = 6
const EDGE_ANGLE_DEGREES = 30
const FOCUS_MIN_RISE = 0.85
const WALK_SHADOW_M = 170
const WALK_SHADOW_STEP_M = 25
const STREET_NAME_REACH_M = 18
const SLOW_FRAME_MS = 45
const SLOW_FRAMES = 12
const LEAST_PIXEL_RATIO = 0.6

interface StreetLevel extends TreeData {
	lamps: [number, number][]
	streets: [name: string, line: [number, number][]][]
}

type BuildingMesh = THREE.Mesh<THREE.BufferGeometry, THREE.MeshStandardMaterial>

function surface(color: string, offset = 0): THREE.MeshStandardMaterial {
	return new THREE.MeshStandardMaterial({
		color,
		roughness: 1,
		polygonOffset: offset !== 0,
		polygonOffsetFactor: offset,
		polygonOffsetUnits: offset,
	})
}

export class CityScene {
	onPick: (id: string | null) => void = () => {}
	onStreet: (name: string | null) => void = () => {}
	readonly renderer: THREE.WebGLRenderer
	readonly camera = new THREE.PerspectiveCamera(38, 1, 5, 6000)
	readonly controls: OrbitControls

	readonly scene = new THREE.Scene()
	private readonly shapes = { mesh: new THREE.Group(), block: new THREE.Group() }
	private readonly byId = { mesh: new Map<string, BuildingMesh>(), block: new Map<string, BuildingMesh>() }
	private readonly missing = new Map<string, BuildingMesh>()
	private readonly plain = surface('#f0ede6')
	private readonly plainWater = surface('#83a6b6', 1)
	private readonly selectedMaterial = surface(COLORS.selected)
	private readonly bySource: Record<GeometryKind, THREE.MeshStandardMaterial> = {
		native_mesh: surface(COLORS.native_mesh),
		extrusion: surface(COLORS.extrusion),
		outline_only: surface(COLORS.outline_only, -3),
	}
	readonly sky: Sky
	readonly walker: Walker
	private readonly edges: Partial<Record<'mesh' | 'block', THREE.LineSegments>> = {}
	private readonly realOnly = new THREE.Group()
	private readonly modelOnly = new THREE.Group()
	private water?: BuildingMesh
	private outlines?: LineSegments2
	private options?: ViewOptions
	private last = 0
	private flowing = false
	private slow = 0
	private street: string | null = null
	private shadowAt = new THREE.Vector3(Infinity, 0, 0)
	private selected: string | null = null
	private frame = 0
	private readonly observer: ResizeObserver
	private readonly events = new AbortController()

	private constructor(
		private readonly host: HTMLElement,
		private readonly manifest: Manifest,
		readonly features: Map<string, Feature>,
		readonly terrain: Terrain,
		private readonly streets: StreetLevel['streets'],
		private readonly lite: boolean,
	) {
		this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' })
		this.renderer.setPixelRatio(Math.min(devicePixelRatio, lite ? 1.5 : 2))
		this.renderer.shadowMap.enabled = true
		this.renderer.shadowMap.autoUpdate = false
		this.renderer.domElement.setAttribute('aria-label', 'Interactive 3D model of downtown Providence')
		host.append(this.renderer.domElement)

		this.controls = new OrbitControls(this.camera, this.renderer.domElement)
		this.controls.maxPolarAngle = Math.PI / 2 - 0.03
		this.controls.minDistance = 40
		this.controls.maxDistance = 2500
		this.controls.enableDamping = true
		this.controls.dampingFactor = 0.12
		this.controls.addEventListener('change', this.invalidate)

		this.sky = new Sky(this.scene, this.renderer, lite, this.relight)
		this.walker = new Walker(this.camera, this.renderer.domElement, terrain, this.invalidate)
		this.addSetting()
		this.listenForTaps()
		this.observer = new ResizeObserver(this.resize)
		this.observer.observe(host)
		this.resize()
		this.home()
	}

	static async create(
		host: HTMLElement,
		manifest: Manifest,
		features: Map<string, Feature>,
		onProgress: (fraction: number) => void,
	): Promise<CityScene> {
		const files = ['buildings.glb', 'blocks.glb', 'context.glb'] as const
		const total = files.reduce((sum, f) => sum + (manifest.assets[f].bytes ?? 0), 0)
		const loaded: Record<string, number> = {}
		const loader = new GLTFLoader()
		const load = async (file: string) => {
			const gltf = await loader.loadAsync(DATA_URL + file, (e) => {
				loaded[file] = e.loaded
				onProgress(Math.min(1, Object.values(loaded).reduce((a, b) => a + b, 0) / total))
			})
			return [...gltf.scene.children]
		}
		// Phones get half-size textures and a coarser ground.
		const lite = matchMedia('(pointer: coarse)').matches || Math.min(screen.width, screen.height) < 600
		const [terrain, streetLevel, ...nodes] = await Promise.all([
			Terrain.load(manifest),
			getJson<StreetLevel>('street-level.json'),
			...files.map(load),
		])
		const city = new CityScene(host, manifest, features, terrain, streetLevel.streets, lite)
		try {
			const looks = [...features.values()].flatMap((f) => f.facade ?? [])
			const { materials, sharpen } = await Materials.load(manifest, looks, city.renderer, lite, city.sky)
			city.materials = materials
			city.addGround()
			city.addBuildings('mesh', nodes[0])
			city.addBuildings('block', nodes[1])
			city.addContext(nodes[2])
			city.realOnly.add(plantTrees(streetLevel, terrain, new Date()), placeLamps(streetLevel.lamps, terrain, materials.lampHead()))
			// The sharp aerial photo arrives after the first view.
			sharpen().then(city.invalidate, (e) => console.warn('The sharp aerial photo did not load.', e))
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
		this.scene.add(this.realOnly, this.modelOnly)

		const half = this.manifest.study.side_m / 2
		const corners = [[-half, -half], [half, -half], [half, half], [-half, half]] as const
		const points = corners.flatMap(([x, z], i) => {
			const [toX, toZ] = corners[(i + 1) % 4]
			return Array.from({ length: 100 }, (_, k) => {
				const [px, pz] = [x + ((toX - x) * k) / 100, z + ((toZ - z) * k) / 100]
				return new THREE.Vector3(px, this.terrain.ground(px, pz) + 0.5, pz)
			})
		})
		const boundary = new THREE.LineLoop(
			new THREE.BufferGeometry().setFromPoints(points),
			new THREE.LineBasicMaterial({ color: '#a59b86' }),
		)
		this.modelOnly.add(boundary)
	}

	private addGround() {
		const ground = new THREE.Mesh(this.terrain.geometry(this.lite ? 2 : 1), this.materials.ground)
		ground.receiveShadow = true
		// After the buildings, so ground hidden behind them costs nothing.
		ground.renderOrder = 1
		this.scene.add(ground)
		// Beyond the data a plain surface fades into the haze, so the model does not float.
		const beyond = new THREE.Mesh(new THREE.CircleGeometry(6000, 48), surface('#a9aea9', 4))
		beyond.rotation.x = -Math.PI / 2
		beyond.position.y = -1.5
		this.realOnly.add(beyond)
	}

	/** Point the sun and choose how much ground its shadows cover. */
	private readonly relight = () => {
		const walking = this.walker?.active
		const [west, north, east, south] = this.manifest.study.ground_local_m
		const center = walking ? this.camera.position.clone() : new THREE.Vector3((west + east) / 2, 0, (north + south) / 2)
		this.shadowAt.copy(center)
		this.sky.aim(center, walking ? WALK_SHADOW_M : Math.max(east - west, south - north) * 0.68)
		this.invalidate()
	}

	private addBuildings(shape: 'mesh' | 'block', nodes: THREE.Object3D[]) {
		for (const node of nodes) {
			const mesh = node as BuildingMesh
			const id = mesh.userData.id as string
			if (!this.features.has(id)) throw new Error(`Geometry ${id} has no feature record`)
			mesh.castShadow = mesh.receiveShadow = true
			this.byId[shape].set(id, mesh)
			this.shapes[shape].add(mesh)
		}
		this.scene.add(this.shapes[shape])
	}

	/** Thin lines that make the plain model readable, built when it is first shown. */
	private addEdges(shape: 'mesh' | 'block') {
		const points = [...this.byId[shape].values()].map((mesh) => {
			const edges = new THREE.EdgesGeometry(mesh.geometry, EDGE_ANGLE_DEGREES)
			return edges.getAttribute('position').array as Float32Array
		})
		const merged = new Float32Array(points.reduce((n, p) => n + p.length, 0))
		let offset = 0
		for (const p of points) {
			merged.set(p, offset)
			offset += p.length
		}
		const edges = new THREE.LineSegments(
			new THREE.BufferGeometry().setAttribute('position', new THREE.BufferAttribute(merged, 3)),
			new THREE.LineBasicMaterial({ color: '#5b5140', transparent: true, opacity: 0.28 }),
		)
		edges.raycast = () => {}
		this.shapes[shape].add(edges)
		return edges
	}

	private addContext(nodes: THREE.Object3D[]) {
		for (const node of nodes) {
			const mesh = node as BuildingMesh
			const id = mesh.userData.id as string
			if (id === 'outlines') {
				const { position } = mesh.geometry.attributes
				const index = mesh.geometry.index!
				const segments = new Float32Array(index.count * 3)
				for (let i = 0; i < index.count; i++) {
					const v = index.getX(i)
					segments.set([position.getX(v), position.getY(v), position.getZ(v)], i * 3)
				}
				this.outlines = new LineSegments2(
					new LineSegmentsGeometry().setPositions(segments),
					// Drawn over the buildings, so the alignment stays visible behind walls.
					new LineMaterial({ color: '#0b4f8a', linewidth: 1.6, depthTest: false, transparent: true, opacity: 0.9 }),
				)
				this.outlines.renderOrder = 2
				this.scene.add(this.outlines)
				continue
			}
			mesh.receiveShadow = true
			if (id === 'water') this.water = mesh
			else if (id === 'banks') mesh.material = this.materials.banks
			else if (id === 'decks') {
				mesh.material = this.materials.deck
				mesh.castShadow = true
			} else {
				mesh.material = this.bySource.outline_only
				this.missing.set(id, mesh)
			}
			this.scene.add(mesh)
		}
	}

	apply(options: ViewOptions) {
		const real = options.look === 'real'
		const before = this.options
		this.options = options
		const shape = real ? 'mesh' : options.shape
		this.shapes.mesh.visible = shape === 'mesh'
		this.shapes.block.visible = shape === 'block'
		if (!real) this.edges[shape] ??= this.addEdges(shape)
		for (const edges of Object.values(this.edges)) edges.visible = !real
		this.realOnly.visible = real
		this.modelOnly.visible = !real
		this.materials.setPlain(!real)
		if (this.water) this.water.material = real ? this.materials.water : this.plainWater
		if (this.outlines) this.outlines.visible = !real && options.outlines
		this.paint()
		const sky = real ? options.sky : null
		if (!before || sky !== (before.look === 'real' ? before.sky : null)) this.sky.set(sky)
		this.renderer.shadowMap.needsUpdate = true
		this.invalidate()
	}

	select(id: string | null) {
		this.selected = id
		this.paint()
		this.invalidate()
	}

	private paint() {
		const { look, colorBySource } = this.options ?? {}
		for (const shape of ['mesh', 'block'] as const) {
			for (const [id, mesh] of this.byId[shape]) {
				const feature = this.features.get(id)!
				if (look === 'real' && shape === 'mesh') mesh.material = this.materials.facade(feature.facade!, id === this.selected)
				else if (id === this.selected) mesh.material = this.selectedMaterial
				else if (!colorBySource) mesh.material = this.plain
				else mesh.material = this.bySource[shape === 'block' ? 'extrusion' : feature.geometry]
			}
		}
		for (const [id, mesh] of this.missing) {
			mesh.material = id === this.selected ? this.selectedMaterial : this.bySource.outline_only
		}
	}

	/** Stand on the street: beside a building when one is given, otherwise at the usual starting corner. */
	walk(id: string | null) {
		let [x, z] = this.manifest.walk.start
		let [lookX, lookZ] = this.manifest.walk.look_at
		if (id) {
			const [low, high] = this.features.get(id)!.bounds
			;[lookX, lookZ] = [(low[0] + high[0]) / 2, (low[2] + high[2]) / 2]
			// Far enough back to see the front, on the nearest named street.
			const { point } = this.nearestStreet(lookX, lookZ, true)
			;[x, z] = point
		}
		this.controls.enabled = false
		this.setLens(true)
		this.walker.enter(x, z, lookX, lookZ)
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
		camera.updateProjectionMatrix()
	}

	private nearestStreet(x: number, z: number, open = false) {
		let best = { name: null as string | null, distance: Infinity, point: [x, z] as [number, number] }
		for (const [name, line] of this.streets) {
			for (let i = 1; i < line.length; i++) {
				const [[ax, az], [bx, bz]] = [line[i - 1], line[i]]
				const [dx, dz] = [bx - ax, bz - az]
				const t = THREE.MathUtils.clamp(((x - ax) * dx + (z - az) * dz) / (dx * dx + dz * dz || 1), 0, 1)
				const point: [number, number] = [ax + dx * t, az + dz * t]
				const distance = Math.hypot(x - point[0], z - point[1])
				if (distance < best.distance && !(open && this.terrain.isBlocked(...point))) best = { name, distance, point }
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
	focus(id: string) {
		this.stopWalking()
		const [low, high] = this.features.get(id)!.bounds.map((v) => new THREE.Vector3(...v))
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
		this.invalidate()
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
				if (tap) this.onPick(this.pick(e.clientX, e.clientY))
			},
			{ signal },
		)
	}

	private pick(clientX: number, clientY: number): string | null {
		const rect = this.renderer.domElement.getBoundingClientRect()
		const pointer = new THREE.Vector2(
			((clientX - rect.left) / rect.width) * 2 - 1,
			-((clientY - rect.top) / rect.height) * 2 + 1,
		)
		const ray = new THREE.Raycaster()
		ray.setFromCamera(pointer, this.camera)
		const shape = this.options?.look === 'model' ? this.options.shape : 'mesh'
		const targets = [...this.byId[shape].values(), ...this.missing.values()]
		return (ray.intersectObjects(targets, false)[0]?.object.userData.id as string | undefined) ?? null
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
			const { x, z } = this.camera.position
			if (Math.hypot(x - this.shadowAt.x, z - this.shadowAt.z) > WALK_SHADOW_STEP_M) this.relight()
		} else this.controls.update()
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
		this.sky.dispose()
		this.renderer.dispose()
		this.renderer.domElement.remove()
	}
}
