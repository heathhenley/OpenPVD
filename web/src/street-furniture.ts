import * as THREE from 'three'
import type { Terrain } from './terrain'

export type Tree = [x: number, z: number, height: number, crownRadius: number]

const VARIANTS = 3
const UP = new THREE.Vector3(0, 1, 0)

function random(seed: number) {
	return () => {
		seed = (seed + 0x6d2b79f5) | 0
		let t = Math.imul(seed ^ (seed >>> 15), 1 | seed)
		t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
		return ((t ^ (t >>> 14)) >>> 0) / 2 ** 32
	}
}

/** A bare tree one unit tall, plus where its leaves would sit. */
function growTree(seed: number, depthLimit: number) {
	const next = random(seed)
	const positions: number[] = []
	const normals: number[] = []
	const indices: number[] = []
	const tips: THREE.Vector3[] = []
	const limb = (from: THREE.Vector3, to: THREE.Vector3, r0: number, r1: number, sides: number) => {
		const axis = to.clone().sub(from).normalize()
		const side = new THREE.Vector3(1, 0, 0).cross(axis)
		if (side.lengthSq() < 0.01) side.set(0, 0, 1)
		side.normalize()
		const other = axis.clone().cross(side)
		const start = positions.length / 3
		for (const [point, r] of [[from, r0], [to, r1]] as const) {
			for (let i = 0; i < sides; i++) {
				const a = (i / sides) * Math.PI * 2
				const n = side.clone().multiplyScalar(Math.cos(a)).addScaledVector(other, Math.sin(a))
				positions.push(...n.clone().multiplyScalar(r).add(point).toArray())
				normals.push(...n.toArray())
			}
		}
		for (let i = 0; i < sides; i++) {
			const j = (i + 1) % sides
			indices.push(start + i, start + j, start + sides + i, start + j, start + sides + j, start + sides + i)
		}
	}
	const branch = (from: THREE.Vector3, direction: THREE.Vector3, length: number, radius: number, depth: number) => {
		const to = from.clone().addScaledVector(direction, length)
		limb(from, to, radius, radius * 0.6, depth === 0 ? 6 : 3)
		if (depth >= 2) tips.push(to)
		if (depth === depthLimit) return
		const count = depth === 0 ? 5 : 3
		const turn = next() * 6.28
		for (let i = 0; i < count; i++) {
			const around = turn + (i / count) * 6.28 + next() * 0.5
			const lean = 0.42 + next() * 0.38
			const across = new THREE.Vector3(Math.cos(around), 0, Math.sin(around))
			const heading = direction.clone().multiplyScalar(Math.cos(lean)).addScaledVector(across, Math.sin(lean)).addScaledVector(UP, 0.12).normalize()
			const start = from.clone().lerp(to, depth === 0 ? 0.72 + 0.28 * (i / count) : 0.6 + 0.4 * next())
			branch(start, heading, length * (depth === 0 ? 0.66 : 0.68), radius * 0.52, depth + 1)
		}
	}
	branch(new THREE.Vector3(), new THREE.Vector3(0, 1, 0), 0.36, 0.018, 0)
	const top = Math.max(...tips.map((t) => t.y))
	const geometry = new THREE.BufferGeometry()
	geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
	geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3))
	geometry.setIndex(indices)
	geometry.scale(1, 1 / top, 1)
	return { geometry, tips: tips.map((t) => t.setY(t.y / top)) }
}

/** Crossed cards around the branch tips, with normals pointing out of the crown for soft shading. */
function growLeaves(tips: THREE.Vector3[], seed: number) {
	const next = random(seed)
	const positions: number[] = []
	const normals: number[] = []
	const uvs: number[] = []
	const indices: number[] = []
	const center = new THREE.Vector3(0, 0.62, 0)
	for (const tip of tips) {
		const size = 0.1 + next() * 0.06
		const turn = next() * 3.14
		const u = new THREE.Vector3(Math.cos(turn), next() - 0.5, Math.sin(turn)).normalize().multiplyScalar(size)
		const v = new THREE.Vector3(-Math.sin(turn) * 0.4, 1, Math.cos(turn) * 0.4).normalize().multiplyScalar(size)
		const out = tip.clone().sub(center).normalize()
		const start = positions.length / 3
		for (const [a, b] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
			positions.push(...tip.clone().addScaledVector(u, a).addScaledVector(v, b).toArray())
			normals.push(...out.toArray())
			uvs.push((a + 1) / 2, (b + 1) / 2)
		}
		indices.push(start, start + 1, start + 2, start, start + 2, start + 3)
	}
	const geometry = new THREE.BufferGeometry()
	geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
	geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3))
	geometry.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2))
	geometry.setIndex(indices)
	return geometry
}

function leafTexture() {
	const canvas = document.createElement('canvas')
	canvas.width = canvas.height = 128
	const c = canvas.getContext('2d')!
	const next = random(5)
	for (let i = 0; i < 170; i++) {
		const [a, r] = [next() * 6.28, Math.sqrt(next()) * 54]
		c.fillStyle = `hsl(0 0% ${62 + next() * 38}%)`
		c.beginPath()
		c.ellipse(64 + Math.cos(a) * r, 64 + Math.sin(a) * r, 7, 4, next() * 3.14, 0, 6.28)
		c.fill()
	}
	const texture = new THREE.CanvasTexture(canvas)
	texture.colorSpace = THREE.SRGBColorSpace
	return texture
}

/** Leaf colors in Providence by day of the year, or null while the branches are bare. */
export function foliage(date: Date): string[] | null {
	const day = (Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) - Date.UTC(date.getFullYear(), 0, 1)) / 86400000
	if (day < 110 || day > 325) return null
	if (day < 135) return ['#8fae4a', '#a3b85c', '#7fa046']
	if (day < 280) return ['#4f7a35', '#5b8240', '#456d33']
	return ['#c0792c', '#b4502a', '#c9a13a', '#7d7f38']
}

const bark = new THREE.MeshStandardMaterial({ color: '#5d5348', roughness: 1 })
type Model = { wood: THREE.BufferGeometry; leaves: THREE.BufferGeometry }
/** Trees with every twig for close by, and with main branches only for the rest. */
let models: Record<'fine' | 'light', Model[]> | undefined
let leaf: THREE.MeshStandardMaterial | undefined

/** Trees where the LiDAR found them, at their real height and width. The branches are invented. */
export function plantTrees(trees: Tree[], terrain: Terrain, date: Date, detail: 'fine' | 'light'): THREE.Group {
	const group = new THREE.Group()
	const colors = foliage(date)
	const grow = (limit: number) =>
		Array.from({ length: VARIANTS }, (_, variant) => {
			const { geometry, tips } = growTree(11 + variant * 17, limit)
			return { wood: geometry, leaves: growLeaves(tips, variant) }
		})
	models ??= { fine: grow(3), light: grow(2) }
	leaf ??= new THREE.MeshStandardMaterial({ map: leafTexture(), alphaTest: 0.5, side: THREE.DoubleSide, roughness: 1 })
	models[detail].forEach(({ wood, leaves }, variant) => {
		const own = trees.filter((_, i) => i % VARIANTS === variant)
		if (!own.length) return
		const parts = [new THREE.InstancedMesh(wood, bark, own.length)]
		if (colors) parts.push(new THREE.InstancedMesh(leaves, leaf, own.length))
		const matrix = new THREE.Matrix4()
		const next = random(variant)
		own.forEach(([x, z, height, radius], i) => {
			// The model's crown reaches about 0.3 of its height to each side.
			const width = THREE.MathUtils.clamp((radius * 1.25) / 0.3, height * 0.6, height * 1.3)
			matrix.compose(
				new THREE.Vector3(x, terrain.ground(x, z) - 0.05, z),
				new THREE.Quaternion().setFromAxisAngle(UP, next() * 6.28),
				new THREE.Vector3(width, height, width),
			)
			for (const part of parts) part.setMatrixAt(i, matrix)
			if (colors) parts[1].setColorAt(i, new THREE.Color(colors[Math.floor(next() * colors.length)]))
		})
		for (const part of parts) {
			part.castShadow = part.receiveShadow = true
			part.raycast = () => {}
			group.add(part)
		}
	})
	return group
}

const post = new THREE.CylinderGeometry(0.05, 0.09, 4.3, 8).translate(0, 2.15, 0)
const globe = new THREE.CylinderGeometry(0.24, 0.13, 0.55, 8).translate(0, 4.55, 0)
const iron = new THREE.MeshStandardMaterial({ color: '#23302b', roughness: 0.6 })

/** Simple post-top lamps along the curbs. Their positions are invented. */
export function placeLamps(lamps: [number, number][], terrain: Terrain, head: THREE.Material): THREE.Group {
	const group = new THREE.Group()
	if (!lamps.length) return group
	const matrix = new THREE.Matrix4()
	for (const [geometry, material] of [[post, iron], [globe, head]] as const) {
		const mesh = new THREE.InstancedMesh(geometry, material, lamps.length)
		lamps.forEach(([x, z], i) => mesh.setMatrixAt(i, matrix.makeTranslation(x, terrain.floor(x, z), z)))
		mesh.castShadow = true
		mesh.raycast = () => {}
		group.add(mesh)
	}
	return group
}
