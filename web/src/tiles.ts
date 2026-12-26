import * as THREE from 'three'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { type BuildingIndex, DATA_URL, type Feature, getHeights, getImage, getJson, type Manifest } from './data'
import type { Materials } from './materials'
import { placeLamps, plantTrees, type Tree } from './street-furniture'
import type { Terrain } from './terrain'

/** Many buildings in one mesh. Each part is [number in the tile's list, first index, index count]. */
export type Buildings = THREE.Mesh<THREE.BufferGeometry, THREE.Material>
export type Part = [number: number, start: number, count: number]

export interface Tile {
	key: string
	features: Feature[]
	/** Geometry by source, plus the simple blocks and the thin lines drawn on the plain model. */
	native_mesh?: Buildings
	extrusion?: Buildings
	outline_only?: Buildings
	block?: Buildings
	/** The same buildings as native_mesh with house walls moved in, fetched when first asked for. */
	inset?: Buildings
	outlines?: THREE.Mesh
	edges: Partial<Record<'mesh' | 'inset' | 'block', THREE.LineSegments>>
	facades: THREE.Material
	/** Lamps and trees, the trees in two levels of detail. */
	furniture: THREE.Group
	trees: Record<'fine' | 'light', THREE.Group>
	streets: [name: string, line: [number, number][]][]
	/** Everything above, in the scene while the tile is loaded. */
	group: THREE.Group
}

interface StreetLevel {
	trees: Tree[]
	lamps: [number, number][]
	streets: Tile['streets']
}

const AT_ONCE = 2

/** Keeps the tiles around a point loaded, nearest first, and drops the farthest when room runs out. */
export class Tiles {
	readonly loaded = new Map<string, Tile>()
	private readonly loading = new Map<string, Promise<Tile | null>>()
	private readonly failed = new Set<string>()
	private readonly gltf = new GLTFLoader()
	private readonly size: number
	private readonly inset: Set<string>
	private readonly fetched = new WeakSet<Tile>()
	private center: [x: number, z: number] = [0, 0]
	private reach = 0
	private near = 0
	private gone = false

	constructor(
		manifest: Manifest,
		private readonly index: BuildingIndex,
		private readonly terrain: Terrain,
		private readonly materials: Materials,
		private readonly lite: boolean,
		/** Called when a tile appears, and before it is taken apart. */
		private readonly changed: (tile: Tile, shown: boolean) => void,
	) {
		this.size = manifest.tiles.size_m
		this.inset = new Set(manifest.inset?.tiles)
	}

	key(x: number, z: number) {
		return `${Math.floor(x / this.size)}_${Math.floor(z / this.size)}`
	}

	/** Meters from the center of attention to the nearest point of a tile. */
	private distance(key: string) {
		const [i, j] = key.split('_').map(Number)
		const gap = (at: number, low: number) => Math.max(low * this.size - at, at - (low + 1) * this.size, 0)
		return Math.hypot(gap(this.center[0], i), gap(this.center[1], j))
	}

	private wanted(): string[] {
		const [x, z] = this.center
		const keys: [string, number][] = []
		const cells = (at: number) => [Math.floor((at - this.reach) / this.size), Math.floor((at + this.reach) / this.size)]
		const [[i0, i1], [j0, j1]] = [cells(x), cells(z)]
		for (let i = i0; i <= i1; i++) {
			for (let j = j0; j <= j1; j++) {
				const key = `${i}_${j}`
				if (this.index.has(key) && this.distance(key) <= this.reach) keys.push([key, this.distance(key)])
			}
		}
		return keys.sort((a, b) => a[1] - b[1]).slice(0, this.materials.capacity).map(([key]) => key)
	}

	/** Say where the viewer is, how far around it to show detail, and how close trees must be to show twigs. */
	follow(x: number, z: number, reach: number, near: number) {
		this.center = [x, z]
		this.reach = reach
		this.near = near
		this.setTreeDetail()
		this.fill()
	}

	/** Only trees within a short walk get all their twigs. */
	private setTreeDetail() {
		for (const { key, trees } of this.loaded.values()) {
			trees.fine.visible = this.distance(key) < this.near
			trees.light.visible = !trees.fine.visible
		}
	}

	/** Load one tile now, whatever else is going on. */
	async need(key: string): Promise<Tile | null> {
		if (!this.index.has(key)) return null
		return this.loaded.get(key) ?? this.loading.get(key) ?? this.start(key)
	}

	/** Fetch a tile's houses with their walls moved in, once. Returns true when they arrive. */
	async moveWalls(tile: Tile): Promise<boolean> {
		if (!this.inset.has(tile.key) || this.fetched.has(tile)) return false
		this.fetched.add(tile)
		try {
			const response = await fetch(`${DATA_URL}tiles/${tile.key}/inset.bin`)
			if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`)
			const plain = response.body.pipeThrough(new DecompressionStream('gzip'))
			const gltf = await this.gltf.parseAsync(await new Response(plain).arrayBuffer(), '')
			const mesh = gltf.scene.children[0] as Buildings
			// The tile may have been dropped meanwhile.
			if (this.gone || this.loaded.get(tile.key) !== tile) {
				mesh.geometry.dispose()
				return false
			}
			mesh.castShadow = mesh.receiveShadow = true
			tile.inset = mesh
			tile.group.add(mesh)
			return true
		} catch (e) {
			this.fetched.delete(tile)
			console.warn(`Tile ${tile.key} keeps its original walls.`, e)
			return false
		}
	}

	private fill() {
		for (const key of this.wanted()) {
			if (this.loading.size >= AT_ONCE) return
			if (!this.loaded.has(key) && !this.loading.has(key) && !this.failed.has(key)) void this.start(key)
		}
	}

	private start(key: string): Promise<Tile | null> {
		const job = this.load(key)
			.catch((e) => {
				console.warn(`Tile ${key} did not load.`, e)
				this.failed.add(key)
				return null
			})
			.finally(() => {
				this.loading.delete(key)
				if (!this.gone) this.fill()
			})
		this.loading.set(key, job)
		return job
	}

	private async load(key: string): Promise<Tile | null> {
		const folder = `tiles/${key}/`
		const features = await this.index.features(key)
		const [heights, blocked, streetLevel, pictures, gltf] = await Promise.all([
			getHeights(`${folder}heights.bin`),
			getImage(`${folder}blocked.png`),
			getJson<StreetLevel>(`${folder}street-level.json`),
			this.materials.loadPictures(key),
			features.length ? this.gltf.loadAsync(`${DATA_URL}${folder}buildings.glb`) : null,
		])
		if (this.gone) return null
		this.makeRoom(key)

		const [i, j] = key.split('_').map(Number)
		const ground = { x0: i * this.size, z0: j * this.size, heights, blocked: pixels(blocked) }
		this.terrain.add(key, ground)
		this.materials.show(key, pictures)
		const group = new THREE.Group()
		const plant = (detail: 'fine' | 'light') => plantTrees(streetLevel.trees, this.terrain, new Date(), detail)
		const tile: Tile = {
			key,
			features,
			edges: {},
			facades: this.materials.facades(features.map((f) => f.facade)),
			furniture: new THREE.Group(),
			trees: { fine: plant('fine'), light: plant('light') },
			streets: streetLevel.streets,
			group,
		}
		for (const node of [...(gltf?.scene.children ?? [])]) {
			const mesh = node as Buildings
			mesh.castShadow = mesh.receiveShadow = true
			tile[mesh.userData.id as 'native_mesh' | 'extrusion' | 'outline_only' | 'block' | 'outlines'] = mesh
			group.add(mesh)
		}
		const earth = new THREE.Mesh(this.terrain.geometry(ground, this.lite ? 2 : 1), this.materials.ground)
		earth.receiveShadow = true
		// After the buildings, so ground hidden behind them costs nothing.
		earth.renderOrder = 1
		tile.furniture.add(
			tile.trees.fine,
			tile.trees.light,
			placeLamps(streetLevel.lamps, this.terrain, this.materials.lampHead),
		)
		group.add(earth, tile.furniture)
		this.loaded.set(key, tile)
		this.setTreeDetail()
		this.changed(tile, true)
		return tile
	}

	private makeRoom(key: string) {
		if (this.loaded.size < this.materials.capacity) return
		const keys = [...this.loaded.keys()].filter((k) => k !== key)
		this.drop(keys.reduce((a, b) => (this.distance(b) > this.distance(a) ? b : a)))
	}

	private drop(key: string) {
		const tile = this.loaded.get(key)!
		this.loaded.delete(key)
		this.changed(tile, false)
		this.terrain.remove(key)
		this.materials.hide(key)
		tile.facades.dispose()
		tile.group.traverse((o) => {
			// Trees and lamps share their shapes with every other tile.
			if (o instanceof THREE.InstancedMesh) o.dispose()
			else if (o instanceof THREE.Mesh || o instanceof THREE.LineSegments) o.geometry.dispose()
		})
	}

	dispose() {
		this.gone = true
	}
}

function pixels(image: ImageBitmap): ImageData {
	const canvas = new OffscreenCanvas(image.width, image.height)
	const context = canvas.getContext('2d', { willReadFrequently: true })!
	context.drawImage(image, 0, 0)
	image.close()
	return context.getImageData(0, 0, canvas.width, canvas.height)
}
