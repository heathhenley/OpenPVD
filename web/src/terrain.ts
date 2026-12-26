import * as THREE from 'three'
import { DATA_URL, type Manifest } from './data'

/** Ground heights, bridges and walking obstacles on regular grids. Rows run north to south. */
export class Terrain {
	private readonly west: number
	private readonly north: number
	private readonly step: number
	private readonly columns: number
	private readonly rows: number

	private constructor(
		manifest: Manifest,
		private readonly heights: Int16Array,
		private readonly blocked: ImageData,
	) {
		;[this.west, this.north] = manifest.study.ground_local_m
		;({ step_m: this.step, columns: this.columns, rows: this.rows } = manifest.terrain)
		if (heights.length !== this.columns * this.rows * 2) throw new Error('heights.bin does not match the manifest')
	}

	static async load(manifest: Manifest): Promise<Terrain> {
		const [heights, image] = await Promise.all([
			fetch(`${DATA_URL}heights.bin`).then((r) => {
				if (!r.ok) throw new Error('heights.bin is missing. Run "make data" first.')
				return r.arrayBuffer()
			}),
			new Promise<HTMLImageElement>((resolve, reject) => {
				const i = new Image()
				i.onload = () => resolve(i)
				i.onerror = () => reject(new Error('blocked.png is missing. Run "make data" first.'))
				i.src = `${DATA_URL}blocked.png`
			}),
		])
		const canvas = document.createElement('canvas')
		canvas.width = image.naturalWidth
		canvas.height = image.naturalHeight
		const context = canvas.getContext('2d', { willReadFrequently: true })!
		context.drawImage(image, 0, 0)
		return new Terrain(manifest, new Int16Array(heights), context.getImageData(0, 0, canvas.width, canvas.height))
	}

	private sample(layer: 0 | 1, x: number, z: number): number {
		const c = THREE.MathUtils.clamp((x - this.west) / this.step, 0, this.columns - 1.001)
		const r = THREE.MathUtils.clamp((z - this.north) / this.step, 0, this.rows - 1.001)
		const [i, j] = [Math.floor(r), Math.floor(c)]
		const at = (a: number, b: number) => this.heights[(layer * this.rows + a) * this.columns + b] / 100
		const [v, u] = [r - i, c - j]
		return (at(i, j) * (1 - u) + at(i, j + 1) * u) * (1 - v) + (at(i + 1, j) * (1 - u) + at(i + 1, j + 1) * u) * v
	}

	/** Bare earth. */
	ground = (x: number, z: number) => this.sample(0, x, z)
	/** What feet rest on, bridges included. */
	floor = (x: number, z: number) => this.sample(1, x, z)

	/** Buildings, open water and the edge of the model stop a walker. */
	isBlocked(x: number, z: number): boolean {
		const [c, r] = [Math.round(x - this.west), Math.round(z - this.north)]
		const edge = 3
		if (c < edge || r < edge || c >= this.blocked.width - edge || r >= this.blocked.height - edge) return true
		return this.blocked.data[(r * this.blocked.width + c) * 4] > 127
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

	geometry(stride: number): THREE.BufferGeometry {
		const columns = Math.floor((this.columns - 1) / stride) + 1
		const rows = Math.floor((this.rows - 1) / stride) + 1
		const positions = new Float32Array(columns * rows * 3)
		for (let i = 0; i < rows; i++) {
			for (let j = 0; j < columns; j++) {
				const height = this.heights[i * stride * this.columns + j * stride] / 100
				positions.set([this.west + j * stride * this.step, height, this.north + i * stride * this.step], (i * columns + j) * 3)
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
		const geometry = new THREE.BufferGeometry()
		geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3))
		geometry.setIndex(new THREE.BufferAttribute(indices, 1))
		geometry.computeVertexNormals()
		return geometry
	}
}
