"""Open record shapes that the open stores share (docs/editions.md).

The open reviewer stores return their rows as ``AuditRows``; an extension's stores may share the shape.
This module holds no SQL, no schema and no store; it is a shape module, not a security boundary.
"""


class AuditRows:
    def __init__(self,rows,rowcount):self.rows,self.rowcount,self.position=rows,rowcount,0
    def fetchone(self):
        if self.position==len(self.rows):return None
        row=self.rows[self.position];self.position+=1;return row
    def fetchall(self):
        rows=self.rows[self.position:];self.position=len(self.rows);return rows
    def __iter__(self):
        while (row:=self.fetchone()) is not None:yield row
