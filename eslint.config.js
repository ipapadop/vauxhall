// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

import js from '@eslint/js';
import { defineConfig, globalIgnores } from 'eslint/config';
import globals from 'globals';

const UI = 'vauxhall/dashboard/ui/**/*.js';

export default defineConfig([
    // Python environments and build output hold copies of other JavaScript.
    globalIgnores(['.*/', 'build/', 'dist/', 'vauxhall/dashboard/ui/vendor/']),
    js.configs.recommended,
    {
        linterOptions: { reportUnusedDisableDirectives: 'error' },
        rules: {
            eqeqeq: 'error',
            'no-implicit-globals': 'error',
            'no-var': 'error',
            'prefer-const': 'error',
        },
    },
    {
        files: [UI],
        languageOptions: { globals: globals.browser },
        // The content security policy blocks code made from strings.
        rules: { 'no-eval': 'error', 'no-implied-eval': 'error', 'no-new-func': 'error' },
    },
    {
        files: ['tests/**/*.js'],
        languageOptions: { globals: { ...globals.node, ...globals.browser } },
    },
]);
