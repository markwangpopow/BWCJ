import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
export default defineConfig({
  plugins:[react()],
  server:{host:'127.0.0.1',port:3018,strictPort:true,open:false,
    watch:{ignored:['**/.venv/**','**/replen-svc/**','**/forecast-svc/**','**/data/**','**/dist/**']},
    proxy:{'/api':{target:'http://127.0.0.1:8018',changeOrigin:true}}},
  preview:{host:'127.0.0.1',port:3018,strictPort:true,proxy:{'/api':{target:'http://127.0.0.1:8018',changeOrigin:true}}},
});
