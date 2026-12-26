import * as THREE from 'three'
import type { Place, Stop } from './records'
import type { Terrain } from './terrain'

export type Mark = { kind: 'stops'; at: Stop } | { kind: 'places'; at: Place }

export const MARKER_COLORS = { stops: '#1f5fa8', places: '#b93a10' } as const
const SIZE_PX = 13
const REACH_PX = 14
const ABOVE_GROUND_M = 3.5
const ABOVE_ROOF_M = 3

/** Bus stops and places as dots of one size at any distance, hidden behind whatever stands in front of them. */
export class Markers {
	readonly group = new THREE.Group()
	private readonly sets = new Map<Mark['kind'], { marks: Mark[]; points: THREE.Points }>()

	constructor(private readonly terrain: Terrain) {}

	add(marks: Mark[]) {
		const { kind } = marks[0]
		const positions = marks.flatMap(({ kind, at }) => {
			const [x, z] = kind === 'stops' ? [at[2], at[3]] : [at[3], at[4]]
			const roof = kind === 'places' ? at[6] : null
			return [x, roof === null ? this.terrain.ground(x, z) + ABOVE_GROUND_M : roof + ABOVE_ROOF_M, z]
		})
		const geometry = new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
		const material = new THREE.PointsMaterial({ map: dot(MARKER_COLORS[kind]), size: SIZE_PX, sizeAttenuation: false, alphaTest: 0.4, toneMapped: false })
		const points = new THREE.Points(geometry, material)
		points.renderOrder = 3
		this.group.add(points)
		this.sets.set(kind, { marks, points })
	}

	has(kind: Mark['kind']) {
		return this.sets.has(kind)
	}

	show(kind: Mark['kind'], on: boolean) {
		const set = this.sets.get(kind)
		if (set) set.points.visible = on
	}

	/** The dot under a point on the screen, unless something nearer than `limit` meters covers it. */
	pick(x: number, y: number, width: number, height: number, camera: THREE.Camera, limit: number): Mark | null {
		let best: Mark | null = null
		let reach = REACH_PX
		const at = new THREE.Vector3()
		for (const { marks, points } of this.sets.values()) {
			if (!points.visible) continue
			const { position } = points.geometry.attributes
			marks.forEach((mark, i) => {
				at.fromBufferAttribute(position, i)
				if (at.distanceTo(camera.position) > limit) return
				at.project(camera)
				if (at.z > 1) return
				const away = Math.hypot(((at.x + 1) / 2) * width - x, ((1 - at.y) / 2) * height - y)
				if (away < reach) [best, reach] = [mark, away]
			})
		}
		return best
	}

	dispose() {
		for (const { points } of this.sets.values()) {
			const material = points.material as THREE.PointsMaterial
			material.map!.dispose()
			material.dispose()
			points.geometry.dispose()
		}
	}
}

function dot(color: string): THREE.Texture {
	const canvas = document.createElement('canvas')
	canvas.width = canvas.height = 64
	const context = canvas.getContext('2d')!
	context.arc(32, 32, 26, 0, Math.PI * 2)
	context.fillStyle = color
	context.fill()
	context.lineWidth = 9
	context.strokeStyle = '#fff'
	context.stroke()
	const texture = new THREE.CanvasTexture(canvas)
	texture.colorSpace = THREE.SRGBColorSpace
	return texture
}
