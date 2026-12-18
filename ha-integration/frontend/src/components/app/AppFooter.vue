<script setup lang="ts">
/** Project links and the credit of the panel; a quiet line at the end of the page. */
defineProps<{ t: (key: string) => string }>()

const LINKS = {
  website: 'https://eos.akkudoktor.net',
  forum: 'https://akkudoktor.net/c/akkudoktor-eos/fragen-und-hilfe/85',
  github: 'https://github.com/Akkudoktor-EOS/EOS',
  author: 'https://github.com/szech77',
} as const
</script>

<template>
  <footer class="app-footer">
    <nav :aria-label="t('app.links')">
      <a :href="LINKS.website" target="_blank" rel="noopener noreferrer">eos.akkudoktor.net</a>
      <a :href="LINKS.forum" target="_blank" rel="noopener noreferrer">{{ t('app.link_forum') }}</a>
      <a :href="LINKS.github" target="_blank" rel="noopener noreferrer">GitHub</a>
    </nav>
    <span class="app-credit">{{ t('app.credit') }} <a :href="LINKS.author" target="_blank" rel="noopener noreferrer">Stefan (szech77)</a></span>
  </footer>
</template>
