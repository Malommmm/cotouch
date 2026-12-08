---- MODULE OrderSettlement ----
EXTENDS Naturals

VARIABLES status, totalCents, capturedCount

Init ==
    /\ status = "PENDING"
    /\ totalCents = 1000
    /\ capturedCount = 0

Capture ==
    /\ status = "PENDING"
    /\ status' = "CAPTURED"
    /\ totalCents' = totalCents
    /\ capturedCount' = capturedCount + 1

Next == Capture \/ UNCHANGED <<status, totalCents, capturedCount>>

Inv_NoDoubleCapture == capturedCount <= 1
Inv_CapturedAmountImmutable == (status = "CAPTURED") => (totalCents = 1000)
====
