/** The time now, at most a minute behind, so that texts such as "5 minutes ago" keep up. */
export const clock = $state({ now: Date.now() });

setInterval(() => (clock.now = Date.now()), 60_000);
