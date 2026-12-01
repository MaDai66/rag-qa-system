const BASE = '/api/v1'
const TOKEN_KEY = 'auth_token'

export function getToken() {
  return localStorage.getItem(TOKEN_KEY)
}

export function setToken(token) {
  localStorage.setItem(TOKEN_KEY, token)
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY)
}

// 登录态失效（401）时由 App.vue 注册，用来切回登录页
let onUnauthorized = null
export function setOnUnauthorized(fn) {
  onUnauthorized = fn
}

async function request(path, { method = 'GET', body, query, form } = {}) {
  let url = BASE + path
  if (query) {
    const qs = new URLSearchParams(
      Object.entries(query).filter(([, v]) => v !== undefined && v !== null && v !== '')
    ).toString()
    if (qs) url += '?' + qs
  }

  const init = { method, headers: {} }
  const token = getToken()
  if (token) init.headers['Authorization'] = 'Bearer ' + token
  if (form) {
    init.body = form
  } else if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json'
    init.body = JSON.stringify(body)
  }

  let res
  try {
    res = await fetch(url, init)
  } catch {
    throw new Error('连不上后端，先确认 python server.py 已经跑起来')
  }

  if (res.status === 401) {
    // token 没了/过期/签名不对：清掉本地 token，切回登录页，报后端给的提示
    clearToken()
    if (onUnauthorized) onUnauthorized()
    let detail = ''
    try {
      detail = (await res.json()).message || ''
    } catch { /* body 不是 JSON 就算了 */ }
    throw new Error(detail || '登录已过期，请重新登录')
  }

  if (!res.ok) {
    // 后端出错时也带 JSON body（message 里是真正的原因），别只报 HTTP 码
    let detail = ''
    try {
      detail = (await res.json()).message || ''
    } catch { /* body 不是 JSON 就算了 */ }
    throw new Error(detail || `HTTP ${res.status} ${res.statusText}`)
  }

  const payload = await res.json()
  // 后端的错误也走 HTTP 200，靠 status 字段区分
  if (payload.status !== 'success') throw new Error(payload.message || '请求失败')
  return payload.data
}

export const api = {
  login: (username, password) =>
    request('/auth/login', { method: 'POST', body: { username, password } }),
  me: () => request('/auth/me'),
  changePassword: (oldPassword, newPassword) =>
    request('/auth/password', {
      method: 'POST',
      body: { old_password: oldPassword, new_password: newPassword },
    }),

  listCollections: () => request('/collections/'),
  // B4-A：member 侧栏只取自己 read 授权的知识库（后端裁剪，前端不自行构造）
  listMyCollections: () => request('/collections/my'),
  createCollection: (name) => request('/collections/', { method: 'POST', body: { name } }),
  deleteCollection: (uuid) => request(`/collections/${uuid}`, { method: 'DELETE' }),

  listFiles: (collectionId) => request('/files/', { query: { collection_id: collectionId } }),
  uploadFile: (file, collectionId) => {
    const fd = new FormData()
    fd.append('file', file)
    if (collectionId) fd.append('collection_id', collectionId)
    return request('/files/', { method: 'POST', form: fd })
  },
  deleteFile: (fileId) => request('/files/', { method: 'DELETE', query: { file_id: fileId } }),

  listChunks: (fileId) => request(`/chunks/file/${fileId}`),
  getChunk: (chunkId) => request(`/chunks/chunk/${chunkId}`),

  // S7-B：成绩专业映射（列表/详情需成绩查询权限，审核需管理员）
  listMajorMappings: (status) =>
    request('/scores/major-mappings', { query: { status } }),
  getMajorMapping: (id) => request(`/scores/major-mappings/${id}`),
  reviewMajorMapping: (id, payload) =>
    request(`/scores/major-mappings/${id}`, { method: 'PATCH', body: payload }),

  // S6-A：管理员成绩权限管理（全部 require_db_admin，以后端返回为准）
  createStudentAccount: (studentId) =>
    request('/users/students', { method: 'POST', body: { student_id: studentId } }),
  getScorePermissionCatalog: () => request('/scores/permissions/catalog'),
  listScorePermissionUsers: ({ query, limit, offset } = {}) =>
    request('/scores/permissions/users', { query: { query, limit, offset } }),
  getScorePermissionUser: (userId) =>
    request(`/scores/permissions/users/${encodeURIComponent(userId)}`),
  grantScorePermission: (userId, permission, reason) =>
    request(`/scores/permissions/users/${encodeURIComponent(userId)}/grant`, {
      method: 'POST',
      body: reason ? { permission, reason } : { permission },
    }),
  revokeScorePermission: (userId, permission, reason) =>
    request(`/scores/permissions/users/${encodeURIComponent(userId)}/revoke`, {
      method: 'POST',
      body: reason ? { permission, reason } : { permission },
    }),
  listScorePermissionAudit: ({ userId, limit, offset } = {}) =>
    request('/scores/permissions/audit', { query: { user_id: userId, limit, offset } }),

  // S6-B：学生个人成绩中心（路径与字段以 src/api/v1/scores.py 为准）
  listSemesters: () => request('/scores/semesters'),
  getStudentProfile: (sid) =>
    request(`/scores/student/${encodeURIComponent(sid)}`),
  getStudentSemester: (sid, semesterCode) =>
    request(`/scores/student/${encodeURIComponent(sid)}/semester/${encodeURIComponent(semesterCode)}`),
  getGpaTrend: (sid) =>
    request(`/scores/student/${encodeURIComponent(sid)}/gpa-trend`),
  getRankingTrend: (sid) =>
    request(`/scores/student/${encodeURIComponent(sid)}/ranking-trend`),
  getStudentMetrics: (sid, fields) =>
    request(`/scores/student/${encodeURIComponent(sid)}/metrics`, {
      query: { metrics: fields.join(',') },
    }),
  getScholarships: (sid) =>
    request(`/scores/student/${encodeURIComponent(sid)}/scholarships`),

  // B5：授权管理（后端 grants 接口，全部 require_db_admin，权限以后端为准）
  listUsers: () => request('/users/'),
  listCollectionGrants: (collectionId) => request(`/grants/collection/${collectionId}`),
  grantRead: (userId, collectionId) =>
    request('/grants/', { method: 'POST', body: { user_id: userId, collection_id: collectionId, permission: 'read' } }),
  revokeGrant: (userId, collectionId) =>
    request('/grants/', { method: 'DELETE', query: { user_id: userId, collection_id: collectionId } }),

  getDict: (key) => request(`/dicts/${key}`),
  // 后端收的是裸数组 [{"key":..., "value":...}]，不是包在对象里
  saveDicts: (items) => request('/dicts/batch-upsert', { method: 'POST', body: items }),

  // 身份在 token 里，聊天相关接口不再传 user_id
  chat: (message, collectionId) =>
    request('/chat/', {
      method: 'POST',
      body: { message, collection_id: collectionId || '' },
    }),
  // Agent 聊天接口：collection_id 可省略，例如只查询成绩时。
  agentChat: (message, collectionId) =>
    request('/agent/chat', {
      method: 'POST',
      body: { message, collection_id: collectionId || null },
    }),
  history: () => request('/chat/history', { method: 'POST' }),
  clearHistory: () => request('/chat/clear-history', { method: 'POST' }),
}
