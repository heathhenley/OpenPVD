import * as THREE from 'three'
import type { Terrain } from './terrain'

const EYE_M = 1.7
const WALK_MPS = 2.4
const RUN_MPS = 8
const BODY_M = 0.7
/** A taller step than this, up or down, is a wall or a drop. */
const STEP_M = 1.2
const LOOK_LIMIT = 1.35
const KEYS: Record<string, [forward: number, right: number]> = {
	KeyW: [1, 0],
	ArrowUp: [1, 0],
	KeyS: [-1, 0],
	ArrowDown: [-1, 0],
	KeyA: [0, -1],
	KeyD: [0, 1],
}
const TURNS: Record<string, number> = { ArrowLeft: 1, ArrowRight: -1, KeyQ: 1, KeyE: -1 }

/** First-person movement over the terrain: keys or the on-screen stick to move, drag to look. */
export class Walker {
	active = false
	private readonly stick = { forward: 0, right: 0 }
	private feet = 0
	private yaw = 0
	private pitch = 0
	private readonly held = new Set<string>()
	private readonly events = new AbortController()

	constructor(
		private readonly camera: THREE.PerspectiveCamera,
		canvas: HTMLCanvasElement,
		private readonly terrain: Terrain,
		private readonly moved: () => void,
	) {
		const { signal } = this.events
		let last: { x: number; y: number; id: number } | null = null
		canvas.addEventListener('pointerdown', (e) => {
			if (!this.active || last) return
			last = { x: e.clientX, y: e.clientY, id: e.pointerId }
			canvas.setPointerCapture(e.pointerId)
		}, { signal })
		canvas.addEventListener('pointermove', (e) => {
			if (!this.active || last?.id !== e.pointerId) return
			// Dragging moves the scene with the finger, as in street-level photo viewers.
			const scale = THREE.MathUtils.degToRad(this.camera.fov) / canvas.clientHeight
			this.yaw += (e.clientX - last.x) * scale * 1.3
			this.pitch = THREE.MathUtils.clamp(this.pitch + (e.clientY - last.y) * scale * 1.3, -LOOK_LIMIT, LOOK_LIMIT)
			last = { x: e.clientX, y: e.clientY, id: e.pointerId }
			this.moved()
		}, { signal })
		const release = (e: PointerEvent) => {
			if (last?.id === e.pointerId) last = null
		}
		canvas.addEventListener('pointerup', release, { signal })
		canvas.addEventListener('pointercancel', release, { signal })
		window.addEventListener('keydown', (e) => {
			const typing = e.target instanceof HTMLElement && e.target.matches('input, select, textarea')
			if (!this.active || typing || e.metaKey || e.ctrlKey || e.altKey) return
			if (!(e.code in KEYS || e.code in TURNS || e.key === 'Shift')) return
			this.held.add(e.key === 'Shift' ? 'Shift' : e.code)
			if (e.key !== 'Shift') e.preventDefault()
			this.moved()
		}, { signal })
		window.addEventListener('keyup', (e) => this.held.delete(e.key === 'Shift' ? 'Shift' : e.code), { signal })
		window.addEventListener('blur', () => this.stopMoving(), { signal })
	}

	enter(x: number, z: number, lookX: number, lookZ: number) {
		;[x, z] = this.terrain.nearestOpen(x, z)
		this.active = true
		this.stopMoving()
		this.yaw = Math.atan2(-(lookX - x), -(lookZ - z))
		this.pitch = 0.09
		this.feet = this.terrain.floor(x, z)
		this.camera.position.set(x, this.feet + EYE_M, z)
		this.aim()
	}

	leave() {
		this.active = false
		this.stopMoving()
	}

	/** From the on-screen stick, each from -1 to 1. */
	steer(forward: number, right: number) {
		Object.assign(this.stick, { forward, right })
		this.moved()
	}

	get moving() {
		return this.held.size > 0 || !!this.stick.forward || !!this.stick.right
	}

	private stopMoving() {
		this.held.clear()
		this.stick.forward = this.stick.right = 0
	}

	private aim() {
		this.camera.rotation.set(this.pitch, this.yaw, 0, 'YXZ')
	}

	private isOpen(x: number, z: number, reachX: number, reachZ: number) {
		return !this.terrain.isBlocked(x + reachX, z + reachZ) && Math.abs(this.terrain.floor(x, z, this.feet) - this.feet) < STEP_M
	}

	/** Step forward in time. Movement along a wall slides instead of stopping. */
	update(dt: number) {
		let { forward, right } = this.stick
		for (const code of this.held) {
			forward += KEYS[code]?.[0] ?? 0
			right += KEYS[code]?.[1] ?? 0
			this.yaw += (TURNS[code] ?? 0) * 1.7 * dt
		}
		const length = Math.hypot(forward, right)
		if (length > 0.05) {
			const pace = (this.held.has('Shift') ? RUN_MPS : WALK_MPS) * Math.min(1, length) * dt
			const [sin, cos] = [Math.sin(this.yaw), Math.cos(this.yaw)]
			const dx = ((-sin * forward + cos * right) / length) * pace
			const dz = ((-cos * forward - sin * right) / length) * pace
			const p = this.camera.position
			// Short steps, so a slow frame cannot jump through a thin wall.
			const steps = Math.ceil(pace / 0.4)
			for (let i = 0; i < steps; i++) {
				if (this.isOpen(p.x + dx / steps, p.z, Math.sign(dx) * BODY_M, 0)) p.x += dx / steps
				if (this.isOpen(p.x, p.z + dz / steps, 0, Math.sign(dz) * BODY_M)) p.z += dz / steps
			}
		}
		const p = this.camera.position
		this.feet = this.terrain.floor(p.x, p.z, this.feet)
		p.y += (this.feet + EYE_M - p.y) * Math.min(1, dt * 12)
		this.aim()
	}

	dispose() {
		this.events.abort()
	}
}
