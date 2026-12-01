<script setup>
import { computed, nextTick, onMounted, ref } from 'vue'
import { api, clearToken, getToken, setToken, setOnUnauthorized } from './api'
import { toast, notify } from './toast'
import ChatView from './views/ChatView.vue'
import DocsView from './views/DocsView.vue'
import LoginView from './views/LoginView.vue'
import SettingsDrawer from './views/SettingsDrawer.vue'
import AccessManagement from './views/AccessManagement.vue'
import ScoreMajorMapping from './views/ScoreMajorMapping.vue'
import ScorePermissions from './views/ScorePermissions.vue'
import ScoreCenter from './views/ScoreCenter.vue'
import FirstLoginPassword from './views/FirstLoginPassword.vue'

const collections = ref([])
const activeId = ref('')
const tab = ref(
  new URLSearchParams(window.location.search).get('tab') === 'docs' ? 'docs' : 'chat'
)
// B5：授权管理页签只对 admin 渲染；member 即使手动改 URL 也不会得到入口，
// 且后端 grants 接口 require_db_admin 兜底。
const TAB_ACCESS = 'access'
const TAB_MAP = 'mappings'
const TAB_SCORE_PERMS = 'score-perms'
const TAB_SCORE_CENTER = 'score-center'
// 登录后身份只有一个来源：token。用户不再手动选，聊天永远以当前登录人为准。
const currentUser = ref(null)
const mustChangePassword = ref(false)
const creating = ref(false)
const newName = ref('')
const nameInput = ref(null)
const settingsOpen = ref(false)
const activeCollection = computed(
  () => collections.value.find((c) => c.uuid === activeId.value) || null
)

// 成绩权限由 /auth/login 和 /auth/me 的 score_permissions 返回；
// 这里只做入口展示判断，所有数据接口仍由后端 RBAC 逐次校验。
const scorePermissions = computed(() => (
  Array.isArray(currentUser.value?.score_permissions)
    ? currentUser.value.score_permissions
    : []
))
// 任意成绩权限：控制“映射管理”入口；admin 恒为 true。
const scoreAccess = computed(() => (
  currentUser.value?.role === 'admin' || scorePermissions.value.length > 0
))
// 个人成绩中心：必须是 member、已绑定学号，且拥有 score:personal。
const personalScoreAccess = computed(() => (
  currentUser.value?.role === 'member'
  && Boolean(currentUser.value?.bound_student_id)
  && scorePermissions.value.includes('score:personal')
))

async function loadCollections() {
  try {
    // B4-A：admin 走全量 /collections/，member 走 /collections/my（只含 read 授权库）。
    // 列表只信后端返回，前端不自行构造或推测授权知识库。
    const isAdmin = currentUser.value?.role === 'admin'
    collections.value = (await (isAdmin ? api.listCollections() : api.listMyCollections())) || []
    if (!collections.value.some((c) => c.uuid === activeId.value)) {
      activeId.value = collections.value[0]?.uuid || ''
    }
  } catch (e) {
    notify(e.message, 'error')
  }
}

function onLogin(data) {
  setToken(data.token)
  currentUser.value = {
    ...data.user,
    must_change_password: data.must_change_password === true,
    bound_student_id: data.bound_student_id || '',
    score_permissions: Array.isArray(data.score_permissions) ? data.score_permissions : [],
  }
  mustChangePassword.value = data.must_change_password === true
  settingsOpen.value = false
  // 每次登录都回到对话页，避免沿用上一个账号的管理页签。
  tab.value = 'chat'
  // 首次登录未改密：不加载知识库，只显示强制改密界面
  if (mustChangePassword.value) return
  loadCollections()
}

async function onPasswordChanged() {
  try {
    // 以后端 /auth/me 的最新状态为准，不能由前端自行把标记设为 false
    const me = await api.me()
    currentUser.value = me
    mustChangePassword.value = me.must_change_password === true
    if (mustChangePassword.value) {
      notify('后端仍要求修改密码，请重试', 'error')
      return
    }
    tab.value = 'chat'
    loadCollections()
  } catch (e) {
    notify(e.message, 'error')
  }
}

function logout() {
  clearToken()
  currentUser.value = null
  mustChangePassword.value = false
  activeId.value = ''
  // 退出时重置页签，防止下一个登录账号挂载上一个账号的管理页面。
  tab.value = 'chat'
}

function startCreate() {
  creating.value = true
  newName.value = ''
  nextTick(() => nameInput.value?.focus())
}

async function submitNewCollection() {
  const name = newName.value.trim()
  if (!name) {
    creating.value = false
    return
  }
  try {
    const created = await api.createCollection(name)
    creating.value = false
    await loadCollections()
    if (created?.uuid) activeId.value = created.uuid
  } catch (e) {
    notify(e.message, 'error')
  }
}

async function removeCollection(c) {
  if (!confirm(`删除知识库「${c.name}」？库里的文件记录会一起删掉，不能恢复。`)) return
  try {
    await api.deleteCollection(c.uuid)
    if (activeId.value === c.uuid) activeId.value = ''
    await loadCollections()
  } catch (e) {
    notify(e.message, 'error')
  }
}

function selectCollection(uuid) {
  activeId.value = uuid
}

onMounted(async () => {
  // 任何请求 401 都回到登录页（token 过期 / 被改 / 服务端密钥换了）
  setOnUnauthorized(() => {
    currentUser.value = null
  })
  if (!getToken()) return
  try {
    const me = await api.me()
    currentUser.value = me
    mustChangePassword.value = me.must_change_password === true
    if (mustChangePassword.value) return
    loadCollections()
  } catch {
    // 401 已由 request 清掉 token 并触发 onUnauthorized
  }
})
</script>

<template>
  <LoginView v-if="!currentUser" @success="onLogin" />
  <FirstLoginPassword
    v-else-if="mustChangePassword"
    @changed="onPasswordChanged"
    @logout="logout"
  />
  <div v-else class="app">
    <aside class="sidebar">
      <div class="brand">知识库</div>
      <div class="section-label">知识库列表</div>

      <ul class="kb-list">
        <li
          v-for="c in collections"
          :key="c.uuid"
          :class="{ active: c.uuid === activeId }"
          @click="selectCollection(c.uuid)"
        >
          <span class="kb-name">{{ c.name }}</span>
          <button
            v-if="currentUser.role === 'admin'"
            class="icon-btn"
            title="删除知识库"
            @click.stop="removeCollection(c)"
          >×</button>
        </li>
        <li v-if="!collections.length" class="empty-hint">
          {{ currentUser.role === 'admin' ? '还没有知识库' : '还没有被授权的知识库' }}
        </li>
      </ul>

      <!-- B4-C：知识库新建/删除只对 admin 显示；member 只浏览授权库 -->
      <form v-if="creating && currentUser.role === 'admin'" class="new-kb" @submit.prevent="submitNewCollection">
        <input
          ref="nameInput"
          v-model="newName"
          placeholder="名称，回车确认"
          @blur="creating = false"
          @keydown.esc="creating = false"
        />
      </form>
      <button v-else-if="currentUser.role === 'admin'" class="ghost-btn" @click="startCreate">+ 新建知识库</button>

      <div class="sidebar-foot">
        <div class="user-box">
          <span class="user-box-label">当前用户</span>
          <strong>{{ currentUser.name }}</strong>
          <span class="role-chip">{{ currentUser.role === 'admin' ? '管理员' : '普通成员' }}</span>
          <button class="ghost-btn" @click="logout">退出登录</button>
        </div>
      </div>
    </aside>

    <main class="main">
      <header class="topbar">
        <h1>{{ activeCollection ? activeCollection.name : '未选择知识库' }}</h1>
        <nav class="tabs">
          <button :class="{ on: tab === 'chat' }" @click="tab = 'chat'">对话</button>
          <button :class="{ on: tab === 'docs' }" @click="tab = 'docs'">文档</button>
          <button
            v-if="currentUser.role === 'admin'"
            :class="{ on: tab === TAB_ACCESS }"
            @click="tab = TAB_ACCESS"
          >授权管理</button>
          <button
            v-if="currentUser.role === 'admin' || scoreAccess"
            :class="{ on: tab === TAB_MAP }"
            @click="tab = TAB_MAP"
          >映射管理</button>
          <button
            v-if="currentUser.role === 'admin'"
            :class="{ on: tab === TAB_SCORE_PERMS }"
            @click="tab = TAB_SCORE_PERMS"
          >成绩权限</button>
          <button
            v-if="currentUser.role === 'member' && personalScoreAccess"
            :class="{ on: tab === TAB_SCORE_CENTER }"
            @click="tab = TAB_SCORE_CENTER"
          >成绩中心</button>
        </nav>
        <button
          v-if="currentUser.role === 'admin'"
          class="settings-btn"
          @click="settingsOpen = true"
        >
          设置
        </button>
      </header>

      <ChatView
        v-if="tab === 'chat'"
        :key="'chat-' + activeId + '-' + currentUser.id"
        :collection-id="activeId"
        :user-id="currentUser.id"
      />
      <DocsView
        v-else-if="tab === 'docs'"
        :key="'docs-' + activeId"
        :collection-id="activeId"
        :role="currentUser.role"
      />
      <AccessManagement
        v-else-if="tab === TAB_ACCESS && currentUser.role === 'admin'"
      />
      <ScoreMajorMapping
        v-else-if="tab === TAB_MAP && (currentUser.role === 'admin' || scoreAccess)"
        :role="currentUser.role"
      />
      <ScorePermissions
        v-else-if="tab === TAB_SCORE_PERMS && currentUser.role === 'admin'"
      />
      <ScoreCenter
        v-else-if="tab === TAB_SCORE_CENTER && currentUser.role === 'member' && personalScoreAccess"
      />
    </main>

    <SettingsDrawer v-if="settingsOpen" @close="settingsOpen = false" />

    <div v-if="toast.text" class="toast" :class="toast.kind">{{ toast.text }}</div>
  </div>
</template>
