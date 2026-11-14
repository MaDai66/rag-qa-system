<script setup>
import { ref } from 'vue'
import { api } from '../api'

const emit = defineEmits(['success'])

const username = ref('')
const password = ref('')
const error = ref('')
const loading = ref(false)

async function submit() {
  if (!username.value.trim() || !password.value) {
    error.value = '请输入用户名和密码'
    return
  }
  loading.value = true
  error.value = ''
  try {
    const data = await api.login(username.value.trim(), password.value)
    emit('success', data)
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-wrap">
    <form class="login-card" @submit.prevent="submit">
      <h1>基地知识库</h1>
      <input
        v-model="username"
        placeholder="用户名"
        autocomplete="username"
        @input="error = ''"
      />
      <input
        v-model="password"
        type="password"
        placeholder="密码"
        autocomplete="current-password"
        @input="error = ''"
      />
      <p v-if="error" class="login-error">{{ error }}</p>
      <button class="btn btn-primary" type="submit" :disabled="loading">
        {{ loading ? '登录中…' : '登录' }}
      </button>
    </form>
  </div>
</template>
