// Accumulate high-resolution deltas until a gesture is intentional. Ignore
// the decaying tail of that gesture. Allow a pause, reversal or another
// sustained series of mouse notches to start the next transition.
export function wheelDirection() {
  let last = -Infinity, fired = -Infinity
  let sign = 0, total = 0, locked = false
  return (delta, now) => {
    const direction = Math.sign(delta)
    const amount = Math.abs(delta)
    if (now - last > 145 || direction !== sign ||
        (amount >= 64 && now - fired > 375)) {
      total = 0
      locked = false
    }
    last = now
    sign = direction
    if (locked) return 0
    total += amount
    if (total < 28) return 0
    locked = true
    fired = now
    return sign
  }
}
