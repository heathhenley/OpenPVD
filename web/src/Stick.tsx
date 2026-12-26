import { type PointerEvent, useRef, useState } from 'react'

const REACH_PX = 44

/** Thumb stick for walking on touch screens. */
export function Stick(props: { onMove: (forward: number, right: number) => void }) {
	const [knob, setKnob] = useState({ x: 0, y: 0 })
	const pointer = useRef<number | null>(null)
	const move = (e: PointerEvent<HTMLDivElement>) => {
		if (pointer.current !== e.pointerId) return
		const box = e.currentTarget.getBoundingClientRect()
		const x = e.clientX - box.left - box.width / 2
		const y = e.clientY - box.top - box.height / 2
		const scale = Math.min(1, REACH_PX / Math.max(Math.hypot(x, y), 1))
		setKnob({ x: x * scale, y: y * scale })
		props.onMove((-y * scale) / REACH_PX, (x * scale) / REACH_PX)
	}
	const release = (e: PointerEvent<HTMLDivElement>) => {
		if (pointer.current !== e.pointerId) return
		pointer.current = null
		setKnob({ x: 0, y: 0 })
		props.onMove(0, 0)
	}
	return (
		<div
			className="stick"
			aria-hidden="true"
			onPointerDown={(e) => {
				pointer.current = e.pointerId
				e.currentTarget.setPointerCapture(e.pointerId)
				move(e)
			}}
			onPointerMove={move}
			onPointerUp={release}
			onPointerCancel={release}
		>
			<i style={{ transform: `translate(${knob.x}px, ${knob.y}px)` }} />
		</div>
	)
}
