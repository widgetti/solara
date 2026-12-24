<template>
  <div class="guard-login">
    <h1>{{ data.title }}</h1>
    <guard-button @click="start"><template #label>Log in</template></guard-button>
  </div>
</template>

<script>
module.exports = {
  props: ["data"],
  methods: {
    start() {
      solara.start();
    },
  },
};
</script>

<style id="guard-login">
.guard-login h1 {
  color: rgb(1, 2, 3);
}
</style>
