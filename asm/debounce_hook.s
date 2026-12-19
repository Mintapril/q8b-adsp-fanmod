    .text
    .p2align 4
    .globl debounce_hook
debounce_hook:
    {
        allocframe(#0x18)
    }
    {
        memw(r30+#-0x4) = r0
        memw(r30+#-0x8) = r1
    }
    {
        memw(r30+#-0xc) = r2
    }
    {
        call #-0x11f150
    }
    {
        r3 = memw(r30+#-0x4)
    }
    {
        r4 = memw(r3+#0x8)
    }
    {
        p0 = cmp.gtu(r4, r0)
        if (!p0.new) jump:nt .Lcool
    }
    {
        r5 = ##0x601608e0
    }
    {
        r6 = memw(r5+#0x0)
        r7 = memw(r5+#0x4)
    }
    {
        r8 = memw(r5+#0x8)
        r9 = memw(##0x60237f00)
    }
    {
        r1 = memw(r30+#-0x8)
        r2 = memw(r30+#-0xc)
    }
    {
        p0 = cmp.gt(r7, r1)
        if (!p0.new) jump:nt .Lbypass
    }
    {
        p0 = cmp.gt(r8, r2)
        if (!p0.new) jump:nt .Lbypass
    }
    {
        r10 = memw(##0x602210b4)
    }
    {
        p0 = cmp.gtu(r4, r10)
        if (p0.new) jump:nt .Lbypass
    }
    {
        r9 = add(r9, #1)
    }
    {
        p0 = cmp.gtu(r6, r9)
        if (!p0.new) jump:nt .Lbypass
    }
    {
        r0 = r4
        memw(##0x60237f00) = r9
    }
    {
        dealloc_return
    }
.Lbypass:
    {
        memw(##0x60237f00) = r6
    }
    {
        dealloc_return
    }
.Lcool:
    {
        r5 = #0
    }
    {
        memw(##0x60237f00) = r5
    }
    {
        dealloc_return
    }
