"""Read projected corners of the current UMG objects, never use OCR."""
from . import live_market_query, live_query


def geometry(raw, refs):
    kinds = {'hand', 'item', 'joker', 'seal', 'refresh', 'next'}
    if not refs or any(k not in kinds or type(i) is not int or not 0 <= i < 32 for k, i in refs):
        raise ValueError("Invalid display target")
    choices = ','.join("{'%s',%d}" % (kind, index+1) for kind,index in refs)
    return (live_query._FRAME + live_market_query._DETAILS +
            f" local expected='{raw.encode().hex()}' local slot local refs={{{choices}}} " +
            live_market_query._HELPERS + """
local rows={}
local screen=UE.UWidgetLayoutLibrary.GetViewportSize(world)
rows[1]=table.concat({screen.X,screen.Y},',')
for _,ref in ipairs(refs) do
 local kind,x=ref[1],nil
 slot=ref[2]
 if kind=='hand' and not shop then
  local t=a.longPressBtns[slot]
  x=t and t._widget
 elseif kind=='item' and shop then
  local t=bound(a,a.BindShopItemClicked,a.OnShopItemClicked)
  x=t and t[3]
 elseif kind=='joker' then
  local c=a.JokerCard
  local t=bound(c,c.BindJokerClicked,c.OnJokerClicked)
  x=t and t[2] and t[2].Btn_Click
 elseif kind=='seal' then
  local c=a.TarotCard
  local t=bound(c,c.BindTarotClicked,c.OnTarotClicked)
  x=t and t[2] and t[2].Btn_Click
 elseif kind=='refresh' and shop then x=panel.Btn_1
 elseif kind=='next' and shop then x=panel.Btn_2 end
 if not x or not x:IsVisible() then return 'X/missing_target' end
 local geom=x:GetCachedGeometry()
 local size=slate.GetLocalSize(geom)
 local points={}
 local function add(i,j)
   local pt=slate.LocalToViewport(world,geom,UE.FVector2D(i,j))
   points[#points+1]=string.format('%.1f,%.1f',pt.X,pt.Y)
 end
 add(0,0) add(size.X,0) add(size.X,size.Y) add(0,size.Y)
 rows[#rows+1]=table.concat(points,',')
end
return table.concat(rows,';')
""")
