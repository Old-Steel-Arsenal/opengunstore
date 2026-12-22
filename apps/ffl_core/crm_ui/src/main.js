import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import './index.css'
import App from './App.vue'
import { prefs, savePrefs } from './api.js'
import ConversationList from './views/ConversationList.vue'
import Conversation from './views/Conversation.vue'
import OtherMail from './views/OtherMail.vue'
import Customers from './views/Customers.vue'
import Customer from './views/Customer.vue'
import Settings from './views/Settings.vue'

// Before the router reads the address. New CRM in the old one's menu: from now on this one, opened on the record the old one showed.
if (new URLSearchParams(window.location.search).has('switch')) {
  if (prefs.version !== 'new') savePrefs({ version: 'new' })
  const from = document.referrer && new URL(document.referrer)
  const [, kind, name] = (from && from.origin === window.location.origin && from.pathname.match(/^\/crm\/(deals|leads)\/([^/]+)$/)) || []
  window.history.replaceState(null, '', '/conversations' + (name && !/^view$/.test(name) ? `/${kind === 'deals' ? 'c' : 'mail'}/${name}` : ''))
}

const list = (view) => ({ path: '/' + view, component: ConversationList, props: { view } })
const router = createRouter({
  history: createWebHistory('/conversations'),
  routes: [
    { path: '/', redirect: () => prefs.start },
    ...['inbox', 'mine', 'sell', 'all'].map(list),
    { path: '/c/:name', name: 'conversation', component: Conversation, props: (r) => ({ doctype: 'CRM Deal', name: r.params.name }) },
    { path: '/mail/:name', name: 'mail', component: Conversation, props: (r) => ({ doctype: 'CRM Lead', name: r.params.name }) },
    { path: '/other', component: OtherMail },
    { path: '/customers', component: Customers },
    { path: '/customers/:contact', name: 'customer', component: Customer, props: true },
    { path: '/settings/:tab?', component: Settings, props: true },
    { path: '/:rest(.*)', redirect: '/' },
  ],
})

createApp(App).use(router).mount('#app')
