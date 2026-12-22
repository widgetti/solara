<template>
  <div>placeholder</div>
</template>

<script>
module.exports = {
  mounted() {
    this.shown = true;
  },
  watch: {
    shown(value) {
      // the server has the last word after a reconnect: it did not get our update, so report again
      if (!value) {
        this.shown = true;
      }
    },
  },
};
</script>
