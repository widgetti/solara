<template>
  <button @click="$emit('click')"><slot name="label"></slot></button>
</template>

<script>
export default {
  name: "GuardButton",
};
</script>
