import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import ObservationTimeView from '@/views/ObservationTimeView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/observation-time', name: 'observation-time', component: ObservationTimeView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
