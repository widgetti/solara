// Lazy-loaded KaTeX chunk — only downloaded if math delimiters exist in the DOM.

import 'katex/dist/katex.min.css';
import renderMathInElement from 'katex/dist/contrib/auto-render';

const latexDelimiters = [
    { left: '$$', right: '$$', display: true },
    { left: '$', right: '$', display: false },
    { left: '\\(', right: '\\)', display: false },
    { left: '\\[', right: '\\]', display: true },
];

export function typesetNode(node) {
    renderMathInElement(node, { delimiters: latexDelimiters });
}

export function renderDocument() {
    renderMathInElement(document, { delimiters: latexDelimiters });
}
