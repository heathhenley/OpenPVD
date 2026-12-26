import * as THREE from 'three'
import type { Manifest } from './data'

const NO_DECK = -32768
const CENTIMETERS = 100
/** Someone this far below a deck, or closer, steps onto it. */
const STEP_UP_M = 1.5
const SKIRT_M = 4

/** One tile's heights, bridge decks and walking obstacles. */
export interface TileGround {
	x0: number
	z0: number
	/** Centimeters, with one extra point on every side: the bare ground, then the decks above it. */
	heights: Int16Array
	/** One pixel per meter, bright where nobody can walk. */
	blocked: ImageData
}

/** Heights and obstacles across the city: fine in the tiles that are loaded, coarse everywhere else. */
export class Terrain {
	private readonly tiles = new Map<string, TileGround>()
	private readonly size: number
	private readonly step: number
	private readonly side: number

	constructor(
		private readonly manifest: Manifest,
		private readonly wide: Int16Array,
	) {
		this.size = manifest.tiles.size_m
		this.step = manifest.tiles.step_m
		this.side = this.size / this.step + 3
		if (wide.length !== manifest.wide.columns * manifest.wide.rows) throw new Error('ground.bin does not match the manifest')
	}

	add(key: string, tile: TileGround) {
		if (tile.heights.length !== this.side ** 2 * 2) throw new Error(`Tile ${key} has heights of the wrong size`)
		this.tiles.set(key, tile)
	}

	remove(key: string) {
		this.tiles.delete(key)
	}

	private at(x: number, z: number) {
		return this.tiles.get(`${Math.floor(x / this.size)}_${Math.floor(z / this.size)}`)
	}

	/** Bare earth. */
	ground = (x: number, z: number): number => {
		const tile = this.at(x, z)
		if (tile) return bilinear(tile.heights, this.side, this.side, (x - tile.x0) / this.step + 1, (z - tile.z0) / this.step + 1) / CENTIMETERS
		const { extent_m, step_m, columns, rows } = this.manifest.wide
		return bilinear(this.wide, columns, rows, (x - extent_m[0]) / step_m, (z - extent_m[1]) / step_m) / CENTIMETERS
	}

	/** The bridge above or below a point, if there is one. */
	private deck(x: number, z: number): number | null {
		const tile = this.at(x, z)
		if (!tile) return null
		const [c, r] = [(x - tile.x0) / this.step + 1, (z - tile.z0) / this.step + 1]
		const start = this.side ** 2
		const at = (i: number, j: number) => tile.heights[start + i * this.side + j]
		const [i, j] = [Math.floor(r), Math.floor(c)]
		if (Math.min(at(i, j), at(i, j + 1), at(i + 1, j), at(i + 1, j + 1)) !== NO_DECK) {
			return bilinear(tile.heights.subarray(start), this.side, this.side, c, r) / CENTIMETERS
		}
		const near = at(Math.round(r), Math.round(c))
		return near === NO_DECK ? null : near / CENTIMETERS
	}

	/** What feet at a given height rest on: a deck within a step, otherwise the ground under it. */
	floor = (x: number, z: number, feet = Infinity): number => {
		const deck = this.deck(x, z)
		return deck !== null && deck <= feet + STEP_UP_M ? deck : this.ground(x, z)
	}

	/** Buildings, open water and tiles that are not loaded stop a walker. */
	isBlocked(x: number, z: number): boolean {
		;[x, z] = [Math.round(x), Math.round(z)]
		const tile = this.at(x, z)
		return !tile || tile.blocked.data[((z - tile.z0) * tile.blocked.width + x - tile.x0) * 4] > 127
	}

	/** The open spot nearest to a point. */
	nearestOpen(x: number, z: number): [number, number] {
		for (let radius = 0; radius < 120; radius++) {
			const steps = Math.max(1, radius * 6)
			for (let i = 0; i < steps; i++) {
				const a = (i / steps) * Math.PI * 2
				const [px, pz] = [x + Math.cos(a) * radius, z + Math.sin(a) * radius]
				if (!this.isBlocked(px, pz)) return [px, pz]
			}
		}
		return [x, z]
	}

	/** A tile's ground. Its edges fold down, which hides the crack beside the coarser ground around it. */
	geometry({ x0, z0, heights }: TileGround, stride: number): THREE.BufferGeometry {
		const n = this.size / this.step / stride + 1
		const height = (i: number, j: number) => heights[(i + 1) * this.side + j + 1] / CENTIMETERS
		const positions: number[] = []
		const normals: number[] = []
		const normal = new THREE.Vector3()
		const add = (i: number, j: number, drop: number) => {
			const [r, c] = [i * stride, j * stride]
			positions.push(x0 + c * this.step, height(r, c) - drop, z0 + r * this.step)
			normal.set(height(r, c - 1) - height(r, c + 1), 2 * this.step, height(r - 1, c) - height(r + 1, c)).normalize()
			normals.push(normal.x, normal.y, normal.z)
			return positions.length / 3 - 1
		}
		for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) add(i, j, 0)
		const indices: number[] = []
		for (let i = 0; i < n - 1; i++) {
			for (let j = 0; j < n - 1; j++) {
				const a = i * n + j
				indices.push(a, a + n, a + 1, a + 1, a + n, a + n + 1)
			}
		}
		const rim: [number, number][] = []
		for (let k = 0; k < n - 1; k++) rim.push([0, n - 1 - k])
		for (let k = 0; k < n - 1; k++) rim.push([k, 0])
		for (let k = 0; k < n - 1; k++) rim.push([n - 1, k])
		for (let k = 0; k < n - 1; k++) rim.push([n - 1 - k, n - 1])
		const low = rim.map(([i, j]) => add(i, j, SKIRT_M))
		rim.forEach(([i, j], k) => {
			const next = (k + 1) % rim.length
			const [a, b] = [i * n + j, rim[next][0] * n + rim[next][1]]
			indices.push(a, low[k], b, b, low[k], low[next])
		})
		return build(positions, normals, indices)
	}

	/** The coarse ground of the city and its surroundings. */
	wideGeometry(): THREE.BufferGeometry {
		const { extent_m, step_m, columns, rows } = this.manifest.wide
		const positions = new Float32Array(columns * rows * 3)
		for (let i = 0; i < rows; i++) {
			for (let j = 0; j < columns; j++) {
				const k = i * columns + j
				positions.set([extent_m[0] + j * step_m, this.wide[k] / CENTIMETERS, extent_m[1] + i * step_m], k * 3)
			}
		}
		const indices = new Uint32Array((columns - 1) * (rows - 1) * 6)
		let k = 0
		for (let i = 0; i < rows - 1; i++) {
			for (let j = 0; j < columns - 1; j++) {
				const a = i * columns + j
				indices.set([a, a + columns, a + 1, a + 1, a + columns, a + columns + 1], k)
				k += 6
			}
		}
		const geometry = build(positions, null, indices)
		geometry.computeVertexNormals()
		return geometry
	}
}

function build(positions: ArrayLike<number>, normals: ArrayLike<number> | null, indices: ArrayLike<number>) {
	const geometry = new THREE.BufferGeometry()
	geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
	if (normals) geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3))
	geometry.setIndex(new THREE.Uint32BufferAttribute(indices, 1))
	return geometry
}

function bilinear(values: Int16Array, columns: number, rows: number, c: number, r: number): number {
	c = THREE.MathUtils.clamp(c, 0, columns - 1.001)
	r = THREE.MathUtils.clamp(r, 0, rows - 1.001)
	const [i, j] = [Math.floor(r), Math.floor(c)]
	const [v, u] = [r - i, c - j]
	const at = (a: number, b: number) => values[a * columns + b]
	return (at(i, j) * (1 - u) + at(i, j + 1) * u) * (1 - v) + (at(i + 1, j) * (1 - u) + at(i + 1, j + 1) * u) * v
}
