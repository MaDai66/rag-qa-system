<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { notify } from '../toast'

// B5：管理员专用的知识库授权管理。
// 前端只做展示与交互；入口由 App.vue 按 role 渲染，后端 require_db_admin 是最终权限判断。

const users = ref([])
const collections = ref([])
const grants = ref([])
const loading = ref(false)
const usersFailed = ref(false)
const grantsFailed = ref(false)
const granting = ref(false)
const revokingId = ref('')

// 名单请求序号：快速切换知识库时，旧请求即使后返回也不得覆盖新库名单
let grantsReqSeq = 0

const selectedUserId = ref('')
const selectedCollectionId = ref('')

const members = computed(() => users.value.filter((u) => u.role === 'member'))

const userName = (id) => {
  const u = users.value.find((x) => x.id === id)
  return u ? u.name : (id ? id.slice(0, 8) : '')
}

async function loadBase() {
  loading.value = true
  usersFailed.value = false
  try {
    const [us, cs] = await Promise.all([api.listUsers(), api.listCollections()])
    users.value = us || []
    collections.value = cs || []
    // 默认选中第一个库，便于直接看授权名单
    if (!selectedCollectionId.value && collections.value.length) {
      selectedCollectionId.value = collections.value[0].uuid
    }
    await loadGrants()
  } catch (e) {
    notify(e.message, 'error')
    usersFailed.value = true
  } finally {
    loading.value = false
  }
}

async function loadGrants() {
  if (!selectedCollectionId.value) {
    grants.value = []
    grantsFailed.value = false
    return
  }
  const seq = ++grantsReqSeq
  loading.value = true
  grantsFailed.value = false
  try {
    const rows = (await api.listCollectionGrants(selectedCollectionId.value)) || []
    if (seq !== grantsReqSeq) return // 旧请求，丢弃
    grants.value = rows
  } catch (e) {
    if (seq !== grantsReqSeq) return // 旧请求失败，不影响当前
    notify(e.message, 'error')
    grants.value = []
    grantsFailed.value = true
  } finally {
    if (seq === grantsReqSeq) loading.value = false
  }
}

async function onGrant() {
  if (!selectedUserId.value || !selectedCollectionId.value) {
    notify('请先选择用户和知识库', 'error')
    return
  }
  granting.value = true
  try {
    const r = await api.grantRead(selectedUserId.value, selectedCollectionId.value)
    if (r && r.result === 'already_authorized') {
      notify('该用户已拥有此知识库的 read 授权，无需重复授予', 'success')
    } else {
      notify('已授予 read 权限', 'success')
    }
    await loadGrants()
  } catch (e) {
    notify(e.message, 'error')
  } finally {
    granting.value = false
  }
}

async function onRevoke(g) {
  if (!confirm(`撤销「${userName(g.user_id)}」对此知识库的授权？`)) return
  revokingId.value = g.user_id
  try {
    const r = await api.revokeGrant(g.user_id, selectedCollectionId.value)
    if (r && r.revoked === false) {
      notify('未找到该授权记录（可能已被撤销）', 'error')
    } else {
      notify('已撤销授权', 'success')
    }
    await loadGrants()
  } catch (e) {
    notify(e.message, 'error')
  } finally {
    revokingId.value = ''
  }
}

onMounted(loadBase)
</script>

<template>
  <section class="access">
    <div class="access-inner">
      <div v-if="loading && !users.length" class="muted" style="padding: 18px 0">读取中…</div>

      <template v-else>
        <div class="access-grid">
          <div class="access-panel">
            <h3 class="access-title">授予访问权限</h3>
            <label class="access-label">选择用户（仅 member 可选）</label>
            <select v-model="selectedUserId" class="access-select">
              <option value="">请选择用户</option>
              <option v-for="u in members" :key="u.id" :value="u.id">
                {{ u.name }}（{{ u.id.slice(0, 8) }}）
              </option>
            </select>
            <p v-if="usersFailed" class="muted">用户列表加载失败，请重试</p>
            <p v-else-if="!members.length" class="muted">没有可授权的 member 用户</p>

            <label class="access-label">选择知识库</label>
            <select v-model="selectedCollectionId" class="access-select" @change="loadGrants">
              <option value="">请选择知识库</option>
              <option v-for="c in collections" :key="c.uuid" :value="c.uuid">
                {{ c.name }}
              </option>
            </select>
            <p v-if="!collections.length" class="muted">还没有知识库</p>

            <button
              class="btn btn-primary"
              :disabled="granting || !selectedUserId || !selectedCollectionId"
              @click="onGrant"
            >
              {{ granting ? '授予中…' : '授予 read 访问权限' }}
            </button>
          </div>

          <div class="access-panel">
            <h3 class="access-title">当前知识库的授权用户</h3>
            <div v-if="!selectedCollectionId" class="muted">先选择一个知识库</div>
            <div v-else-if="loading" class="muted">读取中…</div>
            <div v-else-if="grantsFailed" class="muted">授权列表加载失败，请重试</div>
            <div v-else-if="!grants.length" class="muted">这个知识库还没有授权用户</div>
            <table v-else class="files">
              <thead>
                <tr>
                  <th>用户</th>
                  <th style="width: 90px">权限</th>
                  <th style="width: 90px"></th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="g in grants" :key="g.user_id">
                  <td>{{ userName(g.user_id) }}（{{ g.user_id.slice(0, 8) }}）</td>
                  <td class="muted">{{ g.permission }}</td>
                  <td class="actions">
                    <button
                      class="danger"
                      :disabled="revokingId === g.user_id"
                      @click="onRevoke(g)"
                    >
                      {{ revokingId === g.user_id ? '撤销中…' : '撤销' }}
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>
    </div>
  </section>
</template>
