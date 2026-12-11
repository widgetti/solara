<template>
  <v-sheet class="solara-file-list" ref="scrollpane"
      @click="clearSelection"
  >
    <v-list
      @click="clearSelection"
    >
      <v-list-item
          v-for="{name, is_file, size} in files"
          :key="name + '|' + is_file"
          @click.stop="emitClick(name, is_file, $event)"
          @mousedown.shift.prevent
          @dblclick="emitDoubleClick(name, is_file)"
          :ripple="!use_selected_names || !isSelected(name)"
          :class="['solara-file-list-item', isSelected(name) ? 'solara-file-list-selected': '']"
      >
        <div class="solara-file-list-row">
          <div class="solara-file-list-icon">
            <v-icon class="text-medium-emphasis">{{ name === '..' ? 'mdi-keyboard-backspace' : is_file ? 'mdi-file-document' : 'mdi-folder' }}</v-icon>
          </div>
          <v-list-item-title :class="['solara-file-list-name', 'solara-file-list-' + (is_file ? 'file' : 'dir')]" :aria-label="name">
            <span
                class="solara-file-list-name-text"
                :data-name="name"
                @mouseenter="showTooltip($event, name)"
                @mouseleave="hideTooltip"
            >{{ name }}</span><span v-if="size" class="solara-file-list-size"> - {{ size }}</span>
          </v-list-item-title>
        </div>
      </v-list-item>
    </v-list>
  </v-sheet>
</template>

<script>
module.exports = {
  data() {
    return {
      click_id: this.selection_state ? this.selection_state.click_id : 0,
      selection_anchor: null,
      range_base: null,
      // Match the Vue 2 template: update highlighting before the Python round trip.
      optimistic_selected_names: this.selected_names || [],
    }
  },
  methods: {
    resetSelectionGesture() {
      this.selection_anchor = null
      this.range_base = null
    },
    clearSelection() {
      this.resetSelectionGesture()
      if (this.use_selected_names) this.optimistic_selected_names = []
      this.clicked = null
    },
    emitClick(name, is_file, event) {
      this.click_id += 1
      let range_selection = null
      if (this.use_selected_names && name !== '..') {
        const selected = this.optimistic_selected_names || []
        const names = this.files.map(file => file.name).filter(name => name !== '..')
        const anchor = names.indexOf(this.selection_anchor)
        if (event.shiftKey && anchor !== -1) {
          if (this.range_base === null) this.range_base = selected.slice()
          const end = names.indexOf(name)
          const range = names.slice(Math.min(anchor, end), Math.max(anchor, end) + 1)
          range_selection = Array.from(new Set(this.range_base.concat(range)))
          this.optimistic_selected_names = range_selection
        } else {
          this.selection_anchor = name
          this.range_base = null
          this.optimistic_selected_names = event.shiftKey || !selected.includes(name)
            ? Array.from(new Set(selected.concat([name])))
            : selected.filter(item => item !== name)
          if (event.shiftKey) range_selection = this.optimistic_selected_names
        }
      }
      this.clicked = { name, is_file }
      this.click_event = { name, is_file, click_id: this.click_id, location: this.location, selected_names: range_selection }
    },
    emitDoubleClick(name, is_file) {
      this.resetSelectionGesture()
      this.click_id += 1
      this.double_clicked = { name, is_file }
      this.double_click_event = { name, is_file, click_id: this.click_id }
    },
    scheduleFit() {
      if (this._fitFrame || this._destroyed) return
      this._fitFrame = requestAnimationFrame(() => {
        this._fitFrame = null
        this.fitNames()
      })
    },
    fitNames() {
      // CSS can only put an ellipsis at the end of a text, and leaves a gap after the last character
      // that fits. We measure the text and cut it ourselves, so the ellipsis can also go in the middle,
      // and the size sits right after the name.
      // To scale to large directories, we only fit the rows in view (rows have a fixed height), and we
      // write the text node directly instead of via Vue data, so the list does not re-render. Vue only
      // writes the text node again when the name changes.
      const scrollpane = this.$refs.scrollpane.$el
      const elements = scrollpane.querySelectorAll('.solara-file-list-name-text')
      if (!elements.length) return
      const firstRow = elements[0].closest('.v-list-item')
      const rowHeight = firstRow.offsetHeight || 28
      // the top of the first row inside the scrolled content of the scroll pane
      const listTop = firstRow.getBoundingClientRect().top - scrollpane.getBoundingClientRect().top - scrollpane.clientTop + scrollpane.scrollTop
      const first = Math.max(0, Math.floor((scrollpane.scrollTop - listTop) / rowHeight) - 5)
      const last = Math.min(elements.length, Math.ceil((scrollpane.scrollTop - listTop + scrollpane.clientHeight) / rowHeight) + 5)
      // read all layout first, then write, so the browser lays out only once
      const rows = []
      for (let i = first; i < last; i++) {
        const element = elements[i]
        const size = element.nextElementSibling
        const sizeWidth = size ? size.getBoundingClientRect().width : 0
        // keep a pixel spare for subpixel rounding; the CSS end ellipsis remains as a fallback
        const available = Math.floor(element.parentElement.clientWidth - sizeWidth - 1)
        const key = this.ellipsis + '|' + available + '|' + (this._fontGeneration || 0)
        if (element._solaraFitKey !== key) rows.push({ element, available, key, style: getComputedStyle(element) })
      }
      const canvas = this._measureCanvas || (this._measureCanvas = document.createElement('canvas'))
      const context = canvas.getContext('2d')
      for (const { element, available, key, style } of rows) {
        context.font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`
        if ('letterSpacing' in context) context.letterSpacing = style.letterSpacing === 'normal' ? '0px' : style.letterSpacing
        const text = this.fitName(context, element.dataset.name, available)
        const node = element.firstChild
        if (node && node.nodeType === Node.TEXT_NODE) {
          if (node.nodeValue !== text) node.nodeValue = text
        } else {
          element.textContent = text
        }
        element._solaraFitKey = key
      }
    },
    fitName(context, name, available) {
      const width = text => context.measureText(text).width
      if (available <= 0 || width(name) <= available) return name
      // cut between user-perceived characters, so we never split an emoji or accented letter
      const parts = typeof Intl !== 'undefined' && Intl.Segmenter
        ? Array.from(new Intl.Segmenter().segment(name), segment => segment.segment)
        // without Intl.Segmenter: a flag (two regional indicators), or a base character with its
        // combining marks and skin tones, plus ZWJ-joined parts; the base is optional so no mark is lost
        : (name.match(/\p{RI}\p{RI}|[^\p{M}\p{EMod}]?[\p{M}\p{EMod}]*(?:‍[^\p{M}\p{EMod}][\p{M}\p{EMod}]*)*/gu) || []).filter(Boolean)
      const cut = this.ellipsis === 'middle'
        ? kept => parts.slice(0, Math.ceil(kept / 2)).join('') + '…' + parts.slice(parts.length - Math.floor(kept / 2)).join('')
        : kept => parts.slice(0, kept).join('') + '…'
      // binary search for the largest number of characters we can keep
      let low = 0
      let high = parts.length - 1
      while (low < high) {
        const middle = Math.ceil((low + high) / 2)
        if (width(cut(middle)) <= available) low = middle
        else high = middle - 1
      }
      return cut(low)
    },
    showTooltip(event, name) {
      // We set the tooltip element directly instead of via Vue data, because a change in data
      // would re-render the whole list, which is slow for large directories.
      const element = event.currentTarget
      const cut = element.textContent !== name || element.scrollWidth > element.clientWidth
      clearTimeout(this._tooltipTimer)
      if (!cut) return
      this._tooltipTimer = setTimeout(() => {
        const tooltip = this._tooltip
        const rect = element.getBoundingClientRect()
        tooltip.textContent = name
        tooltip.style.left = rect.left + 'px'
        tooltip.style.maxWidth = Math.max(200, window.innerWidth - rect.left - 8) + 'px'
        tooltip.style.top = rect.bottom + 4 + 'px'
        tooltip.style.display = ''
        // show it above the name when it does not fit below
        if (rect.bottom + 4 + tooltip.offsetHeight > window.innerHeight) {
          tooltip.style.top = Math.max(0, rect.top - 4 - tooltip.offsetHeight) + 'px'
        }
      }, 300)
    },
    hideTooltip() {
      clearTimeout(this._tooltipTimer)
      if (this._tooltip) this._tooltip.style.display = 'none'
    },
    isSelected(name) {
      if (this.use_selected_names) {
        return (this.optimistic_selected_names || []).indexOf(name) !== -1
      }
      return this.clicked && this.clicked.name === name
    }
  },
  mounted() {
    // The tooltip lives on document.body. Inside a parent with a transform or CSS containment,
    // such as a dialog or a navigation drawer, a position: fixed tooltip moves and gets clipped.
    this._tooltip = document.createElement('div')
    this._tooltip.className = 'solara-file-list-tooltip'
    this._tooltip.style.display = 'none'
    document.body.appendChild(this._tooltip)
    const element = this.$refs.scrollpane.$el
    element.scrollTop = this.scroll_pos

    this._scrollListener = _.debounce((e) => {
      this.scroll_pos = Math.round(element.scrollTop)
    }, 50)
    element.addEventListener('scroll', this._scrollListener)
    element.addEventListener('scroll', this.hideTooltip)
    element.addEventListener('scroll', this.scheduleFit)

    this._resizeObserver = new ResizeObserver(() => this.scheduleFit())
    this._resizeObserver.observe(element)
    // the first fit can run before web fonts load, which changes the text widths
    this._onFontsLoaded = () => {
      this._fontGeneration = (this._fontGeneration || 0) + 1
      this.scheduleFit()
    }
    if (document.fonts) {
      document.fonts.ready.then(this._onFontsLoaded)
      // fonts that only start loading later, such as the bold face for directories
      document.fonts.addEventListener('loadingdone', this._onFontsLoaded)
    }
    this.scheduleFit()
  },
  beforeUnmount() {
    this._destroyed = true
    if (document.fonts) document.fonts.removeEventListener('loadingdone', this._onFontsLoaded)
    this._resizeObserver.disconnect()
    cancelAnimationFrame(this._fitFrame)
    clearTimeout(this._tooltipTimer)
    this._tooltip.remove()
  },
  watch: {
    selected_names(v) {
      if (!this.selection_state) this.optimistic_selected_names = v || []
    },
    selection_state(v) {
      // Match the reply to its click, even when consecutive ranges select the same names.
      if (!v || v.click_id < this.click_id) return
      if (!_.isEqual(v.names, this.optimistic_selected_names)) this.resetSelectionGesture()
      this.optimistic_selected_names = v.names
    },
    files() {
      this.resetSelectionGesture()
      this.hideTooltip()
      this.$nextTick(() => this.scheduleFit())
    },
    ellipsis() {
      this.$nextTick(() => this.scheduleFit())
    },
    location() {
      this.resetSelectionGesture()
    },
    scroll_pos(v) {
      this.$nextTick(() => this.$refs.scrollpane.$el.scrollTop = v);
    }
  }
}
</script>

<style id="solara-file-list">
.solara-file-list {
  height: 400px;
  overflow: auto;
}

.solara-file-list-dir {
  font-weight: bold;
}

.solara-file-list .solara-file-list-selected {
  background-color: #3333;
}

.solara-file-list.v-theme--dark .solara-file-list-selected {
  background-color: #fff3;
}

.solara-file-list .solara-file-list-row {
  align-items: center;
  display: flex;
  min-height: 28px;
  width: 100%;
}

.solara-file-list .solara-file-list-icon {
  align-items: center;
  display: flex;
  flex: 0 0 32px;
  justify-content: center;
  margin-right: 8px;
}

.solara-file-list .solara-file-list-item.v-list-item,
.solara-file-list .v-list-item {
  height: 28px;
  min-height: 0;
  padding: 0;
  padding-inline-end: 0;
  padding-inline-start: 0;
}

.solara-file-list .v-list-item-title {
  line-height: 28px;
}
.solara-file-list .solara-file-list-name {
  display: flex;
  flex: 1 1 0;
  min-width: 0;
}

.solara-file-list .solara-file-list-name-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: pre;
}

.solara-file-list .solara-file-list-size {
  flex: none;
  white-space: pre;
}

.solara-file-list-tooltip {
  background: rgba(97, 97, 97, 0.9);
  border-radius: 4px;
  color: #fff;
  font-size: 14px;
  line-height: 22px;
  overflow-wrap: anywhere;
  padding: 5px 16px;
  pointer-events: none;
  position: fixed;
  /* above Vuetify dialogs and menus */
  z-index: 10000;
}
</style>
