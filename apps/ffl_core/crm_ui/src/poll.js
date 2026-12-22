import { onBeforeUnmount, onMounted } from 'vue'

const EVERY = 60000

/** Runs *load* each minute while the page is looked at, and when the reader comes back to it. */
export function usePolling(load) {
  let last = Date.now()
  const run = () => { if (!document.hidden) { last = Date.now(); load() } }
  const back = () => { if (Date.now() - last > 5000) run() }
  let timer
  onMounted(() => { timer = setInterval(run, EVERY); window.addEventListener('focus', back) })
  onBeforeUnmount(() => { clearInterval(timer); window.removeEventListener('focus', back) })
}
