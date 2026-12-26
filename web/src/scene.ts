import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { LineMaterial } from 'three/addons/lines/LineMaterial.js'
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js'
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { DATA_URL, type Feature, type GeometryKind, type Manifest } from './data'

export const COLORS = {
	native_mesh: '#5f9a93',
	extrusion: '#d3a13b',
	outline_only: '#7b3f98',
	selected: '#f4511e',
} as const

export interface ViewOptions {
	shape: 'mesh' | 'block'
	outlines: boolean
	colorBySource: boolean
}

const TAP_TOLERANCE_PX = 6
const EDGE_ANGLE_DEGREES = 30
const FOCUS_MIN_RISE = 0.85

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
	readonly renderer: THREE.WebGLRenderer
	readonly camera = new THREE.PerspectiveCamera(38, 1, 5, 6000)
	readonly controls: OrbitControls

	readonly scene = new THREE.Scene()
	private readonly shapes = { mesh: new THREE.Group(), block: new THREE.Group() }
	private readonly byId = { mesh: new Map<string, BuildingMesh>(), block: new Map<string, BuildingMesh>() }
	private readonly missing = new Map<string, BuildingMesh>()
	private readonly plain = surface('#f0ede6')
	private readonly selectedMaterial = surface(COLORS.selected)
	private readonly bySource: Record<GeometryKind, THREE.MeshStandardMaterial> = {
		native_mesh: surface(COLORS.native_mesh),
		extrusion: surface(COLORS.extrusion),
		outline_only: surface(COLORS.outline_only, -3),
	}
	private outlines?: LineSegments2
	private options: ViewOptions = { shape: 'mesh', outlines: false, colorBySource: false }
	private selected: string | null = null
	private frame = 0
	private readonly observer: ResizeObserver
	private readonly events = new AbortController()

	private constructor(
		private readonly host: HTMLElement,
		private readonly manifest: Manifest,
		readonly features: Map<string, Feature>,
	) {
		this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' })
		this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2))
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
		const [buildings, blocks, context] = await Promise.all(files.map(load))
		const city = new CityScene(host, manifest, features)
		try {
			city.addBuildings('mesh', buildings)
			city.addBuildings('block', blocks)
			city.addContext(context)
		} catch (error) {
			city.dispose()
			throw error
		}
		city.apply(city.options)
		return city
	}

	private addSetting() {
		const sky = '#e4e5e3'
		this.scene.background = new THREE.Color(sky)
		this.scene.fog = new THREE.Fog(sky, 1500, 4200)

		const [west, north, east, south] = this.manifest.study.ground_local_m
		const ground = new THREE.Mesh(new THREE.PlaneGeometry(east - west, south - north), surface('#dedad0', 2))
		ground.rotation.x = -Math.PI / 2
		ground.position.set((west + east) / 2, 0, (north + south) / 2)
		ground.receiveShadow = true
		this.scene.add(ground)

		const half = this.manifest.study.side_m / 2
		const corners = [[-half, -half], [half, -half], [half, half], [-half, half]] as const
		const boundary = new THREE.LineLoop(
			new THREE.BufferGeometry().setFromPoints(corners.map(([x, z]) => new THREE.Vector3(x, 0.25, z))),
			new THREE.LineBasicMaterial({ color: '#a59b86' }),
		)
		this.scene.add(boundary)

		this.scene.add(new THREE.HemisphereLight('#f7f9ff', '#b8b1a4', 1.75))
		const sun = new THREE.DirectionalLight('#fff6e8', 1.9)
		sun.position.set(820, 700, 230)
		sun.castShadow = true
		sun.shadow.mapSize.set(4096, 4096)
		sun.shadow.bias = -0.0004
		sun.shadow.normalBias = 0.6
		const reach = Math.max(-west, -north, east, south) * 1.25
		Object.assign(sun.shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach, near: 10, far: 2600 })
		this.scene.add(sun)
	}

	private addBuildings(shape: 'mesh' | 'block', nodes: THREE.Object3D[]) {
		const points: Float32Array[] = []
		for (const node of nodes) {
			const mesh = node as BuildingMesh
			const id = mesh.userData.id as string
			if (!this.features.has(id)) throw new Error(`Geometry ${id} has no feature record`)
			mesh.castShadow = mesh.receiveShadow = true
			this.byId[shape].set(id, mesh)
			this.shapes[shape].add(mesh)
			const edges = new THREE.EdgesGeometry(mesh.geometry, EDGE_ANGLE_DEGREES)
			points.push(edges.getAttribute('position').array as Float32Array)
		}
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
		this.scene.add(this.shapes[shape])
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
			if (id === 'water') mesh.material = surface('#83a6b6', 1)
			else if (id === 'roads') mesh.material = surface('#c4bfb2', -1)
			else {
				mesh.material = this.bySource.outline_only
				this.missing.set(id, mesh)
			}
			this.scene.add(mesh)
		}
	}

	apply(options: ViewOptions) {
		this.options = options
		this.shapes.mesh.visible = options.shape === 'mesh'
		this.shapes.block.visible = options.shape === 'block'
		if (this.outlines) this.outlines.visible = options.outlines
		this.paint()
		this.renderer.shadowMap.needsUpdate = true
		this.invalidate()
	}

	select(id: string | null) {
		this.selected = id
		this.paint()
		this.invalidate()
	}

	private paint() {
		for (const shape of ['mesh', 'block'] as const) {
			for (const [id, mesh] of this.byId[shape]) {
				if (id === this.selected) mesh.material = this.selectedMaterial
				else if (!this.options.colorBySource) mesh.material = this.plain
				else mesh.material = this.bySource[shape === 'block' ? 'extrusion' : this.features.get(id)!.geometry]
			}
		}
		for (const [id, mesh] of this.missing) {
			mesh.material = id === this.selected ? this.selectedMaterial : this.bySource.outline_only
		}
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
		const targets = [...this.byId[this.options.shape].values(), ...this.missing.values()]
		return (ray.intersectObjects(targets, false)[0]?.object.userData.id as string | undefined) ?? null
	}

	private readonly resize = () => {
		const { clientWidth: width, clientHeight: height } = this.host
		if (!width || !height) return
		this.camera.aspect = width / height
		this.camera.updateProjectionMatrix()
		this.renderer.setSize(width, height)
		this.renderer.render(this.scene, this.camera)
	}

	/** Draw one frame. Damping keeps asking for more until the camera settles. */
	private readonly invalidate = () => {
		this.frame ||= requestAnimationFrame(() => {
			this.frame = 0
			this.controls.update()
			this.renderer.render(this.scene, this.camera)
		})
	}

	dispose() {
		cancelAnimationFrame(this.frame)
		this.events.abort()
		this.observer.disconnect()
		this.controls.dispose()
		this.renderer.dispose()
		this.renderer.domElement.remove()
	}
}
