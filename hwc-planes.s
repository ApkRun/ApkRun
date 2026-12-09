# ApkRun display fix for Waydroid's hwcomposer.waydroid.so (build sha256 3dcfbc40...).
# Placed at 0x3f120 (body of create_android_wl_buffer: the libhybris android_wlegl path,
# unreachable with minigbm gralloc) and called from create_dmabuf_wl_buffer at 0x3f0a1,
# right after plane 0 was added to the zwp_linux_buffer_params_v1.
#
# Waydroid only ever sends plane 0 and passes minigbm's DRM format through. Camera
# previews and videos are Android YV12, which minigbm stores as one plane tagged with its
# private DRM_FORMAT_YVU420_ANDROID ('9997'); compositors don't know that code, reject
# the buffer, and that protocol error kills Waydroid's display. So:
#  - '9997' buffers: add the V and U planes (Android YV12 layout: chroma stride =
#    align(stride/2, 16), V at stride*h, U after V) and send DRM_FORMAT_YVU420 instead.
#  - real multi-plane minigbm buffers: add planes 1..n-1 from the handle.
#  - anything else: untouched.
# Caller state: rbp = params proxy, r12 = 64-bit modifier, r14 = DRM format for
# create_immed (restored from our save slot), [rsp+0x10] = buffer object, +0x8 handle.
# cros_gralloc_handle: fds 0x0c, strides 0x20, offsets 0x30, height 0x58, format 0x5c,
# magic 0x74, num_planes 0x84, total_size 0x90.
.intel_syntax noprefix
.globl cave_start
cave_start:
    push rbx
    push r12
    push r13
    push r14                            # [rsp+8] after the sub below: caller's format
    sub rsp, 8                          # 16-byte alignment
    mov rax, [rsp + 0x40]               # caller's [rsp+0x10]: buffer object
    mov rbx, [rax + 0x8]                # native_handle
    test rbx, rbx
    jz done
    cmp dword ptr [rbx + 0x74], 0xabcddcba
    jne done
    cmp dword ptr [rbx + 0x5c], 0x37393939   # DRM_FORMAT_YVU420_ANDROID
    je yv12
    mov r13d, [rbx + 0x84]              # num_planes
    cmp r13d, 4
    ja done
    mov r14d, 1
next_plane:
    cmp r14d, r13d
    jae done
    mov edx, [rbx + 0xc + r14*4]
    mov ecx, r14d
    mov r8d, [rbx + 0x30 + r14*4]
    mov r9d, [rbx + 0x20 + r14*4]
    call add_plane
    inc r14d
    jmp next_plane
yv12:
    cmp dword ptr [rbx + 0x84], 1
    jne done
    mov eax, [rbx + 0x20]               # luma stride
    shr eax, 1
    add eax, 15
    and eax, -16
    mov r13d, eax                       # chroma stride
    mov eax, [rbx + 0x58]
    imul eax, [rbx + 0x20]
    add eax, [rbx + 0x30]
    mov r14d, eax                       # V offset
    mov ecx, [rbx + 0x58]
    inc ecx
    shr ecx, 1
    imul ecx, r13d                      # chroma plane size
    lea rdx, [r14 + rcx*2]              # end of U
    cmp rdx, [rbx + 0x90]               # must fit the allocation
    ja done
    mov edx, [rbx + 0xc]
    mov ecx, 1
    mov r8d, r14d
    mov r9d, r13d
    call add_plane                      # V
    mov eax, [rbx + 0x58]
    inc eax
    shr eax, 1
    imul eax, r13d
    add eax, r14d
    mov edx, [rbx + 0xc]
    mov ecx, 2
    mov r8d, eax
    mov r9d, r13d
    call add_plane                      # U
    mov qword ptr [rsp + 8], 0x32315659 # caller's format := DRM_FORMAT_YVU420
done:
    add rsp, 8
    pop r14
    pop r13
    pop r12
    pop rbx
    lea rsi, [rip + params_listener]    # the instruction the hook replaced
    ret
# params.add(fd=edx, plane=ecx, offset=r8d, stride=r9d, modifier=r12)
add_plane:
    sub rsp, 8
    push r12                            # modifier_lo
    mov rax, r12
    shr rax, 32
    push rax                            # modifier_hi
    mov rdi, rbp
    mov esi, 1                          # ZWP_LINUX_BUFFER_PARAMS_V1_ADD
    xor eax, eax
    call wl_proxy_marshal_plt
    add rsp, 24
    ret
