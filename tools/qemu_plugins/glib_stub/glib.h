/* Minimal stand-in for <glib.h> when the host has no glib development headers.
 * qemu-plugin.h (QEMU_PLUGIN_VERSION 4) only names these two types through
 * pointers in register-access APIs this plugin does not call. */
#ifndef COMPILER_WORKFLOW_GLIB_STUB_H
#define COMPILER_WORKFLOW_GLIB_STUB_H
typedef struct _GArray GArray;
typedef struct _GByteArray GByteArray;
#endif
