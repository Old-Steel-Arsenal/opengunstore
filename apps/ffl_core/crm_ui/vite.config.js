import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import frappeui from 'frappe-ui/vite'

// Built into the app's public folder; www/conversations.py finds the files through the manifest.
export default defineConfig({
  plugins: [frappeui({ frappeProxy: false, lucideIcons: true, jinjaBootData: false, buildConfig: false }), vue()],
  base: '/assets/ffl_core/crm_ui/',
  build: {
    outDir: '../ffl_core/public/crm_ui',
    emptyOutDir: true,
    manifest: true,
    rollupOptions: { input: 'src/main.js' },
  },
})
