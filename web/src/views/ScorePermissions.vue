<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { notify } from '../toast'

// S6-A：管理员成绩权限管理。
// 所有授权状态以后端返回为准，grant/revoke 后重新拉取详情，不在前端推断成功。

const FALLBACK_PERMISSIONS = [
  { code: 'score:personal', label: '查询本人各学期成绩' },
  { code: 'score:gpa_trend', label: '查询本人 GPA 趋势' },
  { code: 'score:ranking_trend', label: '查询本人排名趋势' },
  { code: 'score:rankings', label: '查看脱敏后的全校排名榜' },
  { code: 'score:stats', label: '查看成绩统计' },
  { code: 'score:cross_student', label: '查询其他学生的成绩' },
]

const catalog = ref([])
const users = ref([])
const items = ref([])
const total = ref(0)
const offset = ref(0)
const PAGE_SIZE = 20

const query = ref('')
const loadingList = ref(false)
const listError = ref('')
const loadingDetail = ref(false)
const acting = ref('')
const detail = ref(null)

const creating = ref(false)
const newStudentId = ref('')
const createError = ref('')
const created = ref(null)

const permissions = computed(() => (catalog.value.length ? catalog.value : FALLBACK_PERMISSIONS))
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const page = computed(() => Math.floor(offset.value / PAGE_SIZE) + 1)

function statusText(status) {
  return status === 1 ? '启用' : '停用'
}

function actionText(action) {
  return action === 'grant' ? '授予' : action === 'revoke' ? '撤销' : action || '-'
}

function fmtTime(value) {
  return value ? String(value).replace('T', ' ').slice(0, 19) : '-'
}

function userName(id) {
  const user = users.value.find((u) => u.id === id)
  return user ? user.name : (id ? id.slice(0, 12) : '-')
}

function permLabel(code) {
  const permission = permissions.value.find((p) => p.code === code)
  return permission ? permission.label : code
}

function hasPermission(code) {
  return !!detail.value && Array.isArray(detail.value.permissions)
    && detail.value.permissions.includes(code)
}

async function loadCatalog() {
  try {
    const rows = await api.getScorePermissionCatalog()
    if (Array.isArray(rows) && rows.length) catalog.value = rows
  } catch (e) {
    notify(e.message, 'error')
  }
}

async function loadUsers() {
  try {
    users.value = (await api.listUsers()) || []
  } catch {
    // 操作者姓名只是展示增强，失败时回退显示用户 ID
  }
}

async function loadList(nextOffset = offset.value) {
  loadingList.value = true
  listError.value = ''
  try {
    const data = (await api.listScorePermissionUsers({
      query: query.value.trim() || undefined,
      limit: PAGE_SIZE,
      offset: nextOffset,
    })) || {}
    items.value = data.items || []
    total.value = data.total || 0
    offset.value = nextOffset
  } catch (e) {
    notify(e.message, 'error')
    items.value = []
    total.value = 0
    listError.value = e.message || '成绩权限用户列表加载失败'
  } finally {
    loadingList.value = false
  }
}

function search() {
  loadList(0)
}

function prevPage() {
  if (offset.value >= PAGE_SIZE) loadList(offset.value - PAGE_SIZE)
}

function nextPage() {
  if (offset.value + PAGE_SIZE < total.value) loadList(offset.value + PAGE_SIZE)
}

async function loadDetail(userId) {
  loadingDetail.value = true
  try {
    const data = await api.getScorePermissionUser(userId)
    if (!data) {
      notify('用户不存在', 'error')
      detail.value = null
      return
    }
    detail.value = data
  } catch (e) {
    notify(e.message, 'error')
    detail.value = null
  } finally {
    loadingDetail.value = false
  }
}

function openDetail(item) {
  loadDetail(item.id)
}

async function grant(permission) {
  if (!detail.value || acting.value) return
  const userId = detail.value.user.id

  // score:cross_student 可查询其他学生成绩，授予前二次确认并记录原因。
  // 原因直接传给后端 PermissionChangeRequest.reason，由后端写入审计。
  let reason
  if (permission === 'score:cross_student') {
    if (!window.confirm(
      `确认授予「${permLabel(permission)}」？\n该权限允许该用户查询其他学生的成绩。`
    )) return
    const input = window.prompt('授权原因（可选，将写入权限审计）', '')
    if (input === null) return
    const trimmed = input.trim()
    if (trimmed.length > 255) {
      notify('授权原因不能超过 255 字', 'error')
      return
    }
    reason = trimmed || undefined
  }

  acting.value = permission
  try {
    const res = await api.grantScorePermission(userId, permission, reason)
    if (res && res.result === 'created') {
      notify(`已授予：${permLabel(permission)}`, 'success')
    } else if (res && res.result === 'already_granted') {
      notify('该用户已拥有此权限，无需重复授予', 'success')
    } else {
      notify('授权结果未知，已刷新权限状态', 'error')
    }
    await Promise.all([loadDetail(userId), loadList()])
  } catch (e) {
    notify(e.message, 'error')
  } finally {
    acting.value = ''
  }
}

async function revoke(permission) {
  if (!detail.value || acting.value) return
  const userId = detail.value.user.id
  acting.value = permission
  try {
    const res = await api.revokeScorePermission(userId, permission)
    if (res && res.revoked === true) {
      notify(`已撤销：${permLabel(permission)}`, 'success')
    } else if (res && res.revoked === false) {
      notify('未找到该授权记录，权限状态已刷新', 'success')
    } else {
      notify('撤销结果未知，已刷新权限状态', 'error')
    }
    await Promise.all([loadDetail(userId), loadList()])
  } catch (e) {
    notify(e.message, 'error')
  } finally {
    acting.value = ''
  }
}

async function createAccount() {
  const studentId = newStudentId.value.trim()
  if (!studentId) {
    notify('请输入学号', 'error')
    return
  }
  creating.value = true
  createError.value = ''
  created.value = null
  try {
    const data = await api.createStudentAccount(studentId)
    const user = (data && data.user) || {}
    if (!user.id || !user.username || !data.initial_password) {
      notify('创建响应缺少必要字段，请刷新后确认', 'error')
      return
    }
    created.value = {
      userId: user.id,
      name: user.name || '',
      studentId: data.bound_student_id || studentId,
      username: user.username,
      initialPassword: data.initial_password,
    }
    newStudentId.value = ''
    await loadList(0)
    await loadDetail(user.id)
  } catch (e) {
    createError.value = e.message
    notify(e.message, 'error')
  } finally {
    creating.value = false
  }
}

async function copyInitialPassword() {
  if (!created.value) return
  try {
    await navigator.clipboard.writeText(created.value.initialPassword)
    notify('初始密码已复制', 'success')
  } catch {
    notify('复制失败，请手动选中密码复制', 'error')
  }
}

function closeCreated() {
  created.value = null
}

onMounted(() => {
  loadCatalog()
  loadUsers()
  loadList(0)
})
</script>

<template>
  <section class="score-perms">
    <div class="perms-inner">
      <div class="perms-head">
        <div>
          <h2 class="perms-title">成绩权限管理</h2>
          <p class="muted">
            按学号创建学生账号后，可单独授予或撤销六项成绩权限。
            所有结果以服务端返回为准，页面会在操作后重新读取权限状态。
          </p>
        </div>
        <button class="btn" :disabled="loadingList" @click="loadCatalog(); loadUsers(); loadList(offset)">
          刷新
        </button>
      </div>

      <div class="panel">
        <h3>创建学生账号</h3>
        <form class="create-row" @submit.prevent="createAccount">
          <input
            v-model="newStudentId"
            placeholder="输入学号，姓名由系统自动查询"
            :disabled="creating"
          />
          <button class="btn btn-primary" type="submit" :disabled="creating || !newStudentId.trim()">
            {{ creating ? '创建中…' : '创建账号' }}
          </button>
        </form>
        <p v-if="createError" class="error-text">{{ createError }}</p>

        <div v-if="created" class="create-result">
          <div class="create-grid">
            <div><span class="muted">姓名</span><strong>{{ created.name || '-' }}</strong></div>
            <div><span class="muted">学号</span><strong>{{ created.studentId }}</strong></div>
            <div><span class="muted">用户名</span><strong>{{ created.username }}</strong></div>
          </div>
          <div class="password-box">
            <div>
              <span class="muted">初始密码（仅显示一次）</span>
              <code class="password-value">{{ created.initialPassword }}</code>
            </div>
            <button class="btn" type="button" @click="copyInitialPassword">复制</button>
          </div>
          <div class="create-actions">
            <span class="muted">请把用户名和初始密码交给学生；关闭后无法再次查看。</span>
            <button class="btn" type="button" @click="closeCreated">关闭</button>
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="list-head">
          <h3>学生账号</h3>
          <form class="search-row" @submit.prevent="search">
            <input v-model="query" placeholder="姓名 / 学号 / 用户名" />
            <button class="btn" type="submit" :disabled="loadingList">搜索</button>
          </form>
        </div>

        <div v-if="loadingList" class="muted">读取中…</div>
        <div v-else-if="listError" class="list-error">
          <span>{{ listError }}</span>
          <button class="btn" type="button" @click="loadList(offset)">重试</button>
        </div>
        <div v-else-if="!items.length" class="muted">暂无学生账号</div>
        <table v-else class="files">
          <thead>
            <tr>
              <th>姓名</th>
              <th>学号</th>
              <th>用户名</th>
              <th>状态</th>
              <th>权限</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in items"
              :key="item.id"
              :class="{ selected: detail && detail.user.id === item.id }"
            >
              <td>{{ item.name || '-' }}</td>
              <td>{{ item.bound_student_id || '-' }}</td>
              <td>{{ item.username || '-' }}</td>
              <td>
                <span class="status-tag" :class="item.status === 1 ? 'approved' : 'rejected'">
                  {{ statusText(item.status) }}
                </span>
              </td>
              <td>{{ (item.permissions || []).length }} 项</td>
              <td class="actions">
                <button @click="openDetail(item)">详情</button>
              </td>
            </tr>
          </tbody>
        </table>

        <div v-if="!listError" class="pager">
          <button class="btn" :disabled="offset <= 0 || loadingList" @click="prevPage">上一页</button>
          <span class="muted">第 {{ page }} / {{ totalPages }} 页，共 {{ total }} 人</span>
          <button
            class="btn"
            :disabled="offset + PAGE_SIZE >= total || loadingList"
            @click="nextPage"
          >下一页</button>
        </div>
      </div>

      <div v-if="detail" class="panel">
        <div class="detail-head">
          <div>
            <h3>{{ detail.user.name || '-' }}</h3>
            <p class="muted">
              学号：{{ detail.bound_student_id || '未绑定' }}
              · 用户名：{{ detail.user.username || '-' }}
              · 状态：{{ statusText(detail.user.status) }}
              · {{ detail.user.must_change_password ? '待首次改密' : '已改密' }}
            </p>
          </div>
          <button class="btn" @click="detail = null">关闭</button>
        </div>

        <p v-if="detail.user.role === 'admin'" class="muted admin-note">
          管理员默认拥有全部成绩权限，无需授权。
        </p>
        <div v-else class="perm-grid">
          <div
            v-for="p in permissions"
            :key="p.code"
            class="perm-item"
            :class="{ on: hasPermission(p.code) }"
          >
            <div class="perm-info">
              <strong>{{ p.label }}</strong>
              <code>{{ p.code }}</code>
            </div>
            <button
              v-if="!hasPermission(p.code)"
              class="btn"
              :disabled="!!acting"
              @click="grant(p.code)"
            >授予</button>
            <button
              v-else
              class="btn btn-danger"
              :disabled="!!acting"
              @click="revoke(p.code)"
            >撤销</button>
          </div>
        </div>

        <h3 class="audit-title">权限变更审计</h3>
        <div v-if="!detail.audit || !detail.audit.length" class="muted">暂无审计记录</div>
        <table v-else class="files">
          <thead>
            <tr>
              <th>时间</th>
              <th>操作对象</th>
              <th>权限</th>
              <th>操作</th>
              <th>操作者</th>
              <th>原因</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="a in detail.audit" :key="a.id">
              <td class="muted">{{ fmtTime(a.created_at) }}</td>
              <td>{{ userName(a.target_user_id) }}</td>
              <td><code>{{ a.permission }}</code></td>
              <td>{{ actionText(a.action) }}</td>
              <td>{{ userName(a.operator_id) }}</td>
              <td class="muted">{{ a.reason || '-' }}</td>
            </tr>
          </tbody>
        </table>

        <p class="muted legacy-note">
          旧授权（score_access）：{{ detail.legacy_score_access ? '存在' : '无' }}，仅展示，不参与当前 RBAC。
        </p>
      </div>
    </div>
  </section>
</template>

<style scoped>
.score-perms {
  padding: 18px 0;
}

.perms-inner {
  width: 100%;
  max-width: 1100px;
}

.perms-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.perms-title {
  margin: 0 0 6px;
  font-size: 17px;
}

.panel {
  margin-bottom: 16px;
  padding: 16px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
}

.panel h3 {
  margin: 0 0 12px;
  font-size: 15px;
}

.create-row,
.search-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.create-row input,
.search-row input {
  min-width: 240px;
  flex: 1;
}

.create-result {
  margin-top: 14px;
  padding: 14px;
  border: 1px solid #bbf7d0;
  border-radius: 8px;
  background: #f0fdf4;
}

.create-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
  margin-bottom: 12px;
}

.create-grid span {
  display: block;
  margin-bottom: 2px;
}

.password-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px dashed #86efac;
  border-radius: 6px;
  background: #fff;
}

.password-value {
  display: inline-block;
  margin-top: 4px;
  padding: 4px 8px;
  border-radius: 4px;
  background: #f1f5f9;
  font-family: Consolas, monospace;
  font-size: 14px;
  user-select: all;
}

.create-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-top: 10px;
}

.error-text {
  margin: 8px 0 0;
  color: #b91c1c;
  font-size: 13px;
}

.list-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  color: #b91c1c;
  font-size: 13px;
}

.list-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.list-head h3 {
  margin: 0;
}

.pager {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 12px;
  justify-content: flex-end;
}

table.files tr.selected td {
  background: #eef2ff;
}

.detail-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 12px;
}

.detail-head h3 {
  margin: 0 0 4px;
}

.detail-head p {
  margin: 0;
}

.perm-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 10px;
}

.perm-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
}

.perm-item.on {
  border-color: #86efac;
  background: #f0fdf4;
}

.perm-info {
  min-width: 0;
}

.perm-info strong {
  display: block;
  font-size: 13px;
}

.perm-info code {
  display: block;
  margin-top: 2px;
  color: #64748b;
  font-size: 11px;
  word-break: break-all;
}

.audit-title {
  margin: 18px 0 10px;
}

.legacy-note {
  margin: 10px 0 0;
  font-size: 12px;
}

@media (max-width: 720px) {
  .perms-head,
  .list-head,
  .create-actions,
  .password-box {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
