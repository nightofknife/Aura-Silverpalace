using System.Globalization;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;

namespace Aura.SilverCity;

public partial class MainWindow
{
    static readonly (string Key,string Title)[] MaterialKinds = [
        ("mistletoe","金枝槲寄生"), ("sand","可回收白砂"),
        ("core","短效电激核心"), ("snail","小罐螺")
    ];

    sealed class MaterialLine(string key,string title)
    {
        public readonly string Key=key, Title=title;
        public readonly CheckBox Choice=new() {Content=title,VerticalAlignment=VerticalAlignment.Center};
        public readonly TextBox Count=new() {Text="0",TextAlignment=TextAlignment.Center,Padding=new Thickness(4,6,4,6)};
        public readonly TextBlock Available=Txt("—",14,muted);
        public readonly TextBlock Gain=Txt("—",14,ink,true);
        public readonly TextBlock Inventory=Txt("",12,muted);
        public readonly TextBlock Status=Txt("—",13,muted,true);
        public int? Requested, Refill;
        bool reported;

        public bool Selected => Choice.IsChecked==true;
        public int? Amount => int.TryParse(Count.Text.Trim(),NumberStyles.None,CultureInfo.InvariantCulture,
                                           out int value) ? value : null;

        public void Begin()
        {
            Requested=Selected ? Amount : null;
            reported=false;
            Refill=null;
            Available.Text=Gain.Text="—";
            Inventory.Text="";
            Status.Text=Selected ? "等待检查" : "—";
            Status.Foreground=ColorOf(muted);
            Status.ToolTip=null;
        }

        public void Update(JsonElement result,bool preview)
        {
            static int? Number(JsonElement row,string key) =>
                row.TryGetProperty(key,out var field) && field.ValueKind==JsonValueKind.Number &&
                field.TryGetInt32(out int n) && n>=0 ? n : null;

            // Only a result for this run's target may offer a second pass.
            if (Requested is not int target || result.ValueKind!=JsonValueKind.Object ||
                Number(result,"target")!=target) return;
            reported=true;
            var gained=Number(result,"gained");
            var initial=Number(result,"initial");
            var current=Number(result,"current");
            var shortage=Number(result,"shortage");
            bool complete=result.Flag("complete");
            bool pending=result.TryGetProperty("complete",out var flag) && flag.ValueKind==JsonValueKind.False;
            Available.Text=Number(result,"available")?.ToString() ?? "—";
            Gain.Text=preview || gained==null ? "—" : target==0 ? $"+{gained}" : $"+{gained} / {target}";
            Inventory.Text=current==null ? "" : preview || initial==null ? $"背包 {current}" : $"背包 {initial} → {current}";
            Refill=null;
            if (!preview && pending)
            {
                if (target==0) Refill=0;
                else if (shortage is >0 && shortage<=target && gained==target-shortage) Refill=shortage;
            }
            Status.Text=preview ? "已检查" : complete ? (target==0 ? "已清采" : "已达标") : Refill switch {
                0 => "清采中", >0 => $"还差 {Refill}", _ => "待确认"
            };
            Status.Foreground=ColorOf(preview ? muted : complete ? teal : "#996421");
            Status.ToolTip=result.Text("summary");
        }

        public void Finish()
        {
            if (Refill==0) Status.Text="未清完";
            if (Requested!=null && !reported) Status.Text="未确认";
        }
    }

    // Keep the controls and the last confirmed receipts when another page is open.
    readonly MaterialLine[] materialRows=MaterialKinds.Select(m=>new MaterialLine(m.Key,m.Title)).ToArray();
    readonly TextBlock materialStatus=Txt("可先检查当前可采点位和背包数量。",13,muted);
    readonly TextBlock materialValidation=Txt("",13,muted);
    readonly TextBlock materialSelection=Txt("",13,teal,true);
    readonly TextBlock materialGainLabel=Txt("本次新增",12,muted);
    StackPanel? materialForm;
    Button materialCheck=null!, materialStart=null!, materialRefill=null!;
    bool materialPreview;

    static string DescribeMaterials(Dictionary<string,object> settings)
    {
        var targets=MaterialKinds.Where(m=>settings[m.Key] is true).Select(m=>
            m.Title+((int)settings[m.Key+"_count"]==0 ? " 清采" : $" ≥{settings[m.Key+"_count"]}"));
        return (settings["preview"] is true ? "只检查  " : "采集  ")+string.Join("  ·  ",targets);
    }

    void SetMaterialMessage(string message,bool problem=false)
    {
        materialStatus.Text=message;
        materialStatus.Foreground=ColorOf(problem ? "#A03F32" : teal);
    }

    void ShowMaterials(JsonElement response)
    {
        var type=response.Text("type");
        if (response.TryGetProperty("materials",out var rows) && rows.ValueKind==JsonValueKind.Object)
            foreach (var row in materialRows)
                if (rows.TryGetProperty(row.Key,out var item)) row.Update(item,materialPreview);
        if (type!="progress") foreach (var row in materialRows) row.Finish();
        string message=response.Text("message");
        if (message.Length>0) SetMaterialMessage(message,type=="error");
        UpdateMaterialControls();
    }

    void UpdateMaterialControls()
    {
        if (materialForm==null) return;
        materialForm.IsEnabled=!running;
        var selected=materialRows.Where(r=>r.Selected).ToArray();
        var invalid=selected.FirstOrDefault(r=>r.Amount==null);
        materialSelection.Text=$"已选 {selected.Length} / {materialRows.Length}";
        materialValidation.Text=invalid!=null ? $"{invalid.Title}的目标须为 0 到 {int.MaxValue} 的整数。" :
            selected.Length==0 ? "请至少选择一种材料。" : "";
        materialValidation.Foreground=ColorOf(invalid==null ? muted : "#A03F32");
        foreach (var row in materialRows)
        {
            row.Count.IsEnabled=row.Selected;
            row.Count.Opacity=row.Selected ? 1 : .5;
        }
        materialCheck.IsEnabled=materialStart.IsEnabled=!busy && selected.Length>0 && invalid==null;
        materialRefill.IsEnabled=!busy && !materialSessionChanged && materialRows.Any(r=>r.Refill!=null);
    }

    bool materialSessionChanged;
    void InvalidateMaterialRefill()
    {
        if(materialRows.All(row=>row.Requested==null))return;
        materialSessionChanged=true;
        materialRefill.IsEnabled=false;
        SetMaterialMessage("连接已变化。已保留上次确认值，请先重新检查背包并设置新目标。",true);
    }

    void FillMaterialShortages()
    {
        if (busy || !materialRefill.IsEnabled) return;
        foreach (var row in materialRows)
        {
            row.Choice.IsChecked=row.Refill!=null;
            if (row.Refill is int n) row.Count.Text=n.ToString(CultureInfo.InvariantCulture);
        }
        UpdateMaterialControls();
        materialGainLabel.Text="上次新增";
        materialValidation.Text="已填入剩余目标，请核对后点击“开始采集”。";
    }

    async Task StartMaterials(bool preview)
    {
        if (busy || closing || inspecting || !materialStart.IsEnabled || ExplainInvalidOrder()) return;
        var args=ReadParameters();
        args["preview"]=materialPreview=preview;
        materialSessionChanged=false;
        materialGainLabel.Text="本次新增";
        foreach (var row in materialRows) row.Begin();
        SetMaterialMessage(preview ? "正在检查可采点位和背包数量…" : "正在确认角色位置和可采点位…");
        await Run("materials",args);
    }

    static Grid MaterialGrid(params FrameworkElement[] cells)
    {
        var grid=new Grid();
        double[] widths=[141,104,76,0,96];
        for (int i=0;i<cells.Length;i++)
        {
            grid.ColumnDefinitions.Add(new() { Width=widths[i]>0 ? new GridLength(widths[i]) : new GridLength(1,GridUnitType.Star) });
            Grid.SetColumn(cells[i],i);
            cells[i].VerticalAlignment=VerticalAlignment.Center;
            grid.Children.Add(cells[i]);
        }
        return grid;
    }

    void MaterialsPage()
    {
        PageTitle("材料采集","从大世界开始 · 游戏窗口失焦且未最小化");
        if (materialForm==null)
        {
            materialCheck=Click("只检查",async ()=>await StartMaterials(true));
            materialStart=Click("开始采集",async ()=>await StartMaterials(false),true);
            materialRefill=Click("填入补采缺口",FillMaterialShortages);
            materialRefill.HorizontalAlignment=HorizontalAlignment.Left;
            materialRefill.ToolTip="按上次已确认的缺口调整勾选和数量，不会自动启动。";
            var table=Col(Pair(SprigHeading("采集目标"),materialSelection),
                Space(Txt("目标是本次至少新增的数量，允许多捡。填 0 会尝试采完该材料的全部可达点位。",13,muted),6),
                Space(MaterialGrid(Txt("材料",12,muted),Txt("目标新增",12,muted),Txt("可采点",12,muted),
                                   materialGainLabel,Txt("进度",12,muted)),20,0,0,5));
            foreach (var row in materialRows)
            {
                AutomationProperties.SetName(row.Count,row.Title+"最低新增数量");
                row.Choice.Checked+=(_,_)=>UpdateMaterialControls();
                row.Choice.Unchecked+=(_,_)=>UpdateMaterialControls();
                row.Count.TextChanged+=(_,_)=>UpdateMaterialControls();
                row.Count.GotKeyboardFocus+=(_,_)=>row.Count.SelectAll();
                var line=MaterialGrid(row.Choice,Space(row.Count,right:16),row.Available,
                                      Col(row.Gain,row.Inventory),row.Status);
                table.Children.Add(new Border {Child=line,BorderBrush=ColorOf(Willow.Rule),
                    BorderThickness=new Thickness(0,1,0,0),Padding=new Thickness(0,10,0,10)});
            }
            table.Children.Add(Space(materialValidation,3,0,0,10));
            table.Children.Add(Pair(materialRefill,Row(materialCheck,Space(materialStart,left:10))));
            materialForm=Col(Panel(table),Space(Panel(materialStatus,Willow.Wash,16),14),
                Space(Txt("只检查不会移动角色。可采点位仍需寻路确认，采集进度以背包实际新增为准。",13,muted),12));
        }
        foreach (var row in materialRows)
        {
            readers[row.Key]=()=>row.Selected;
            readers[row.Key+"_count"]=()=>row.Amount ??
                (row.Selected ? throw new ArgumentException(row.Title+"的目标数量无效。") : 0);
        }
        actions.AddRange([materialCheck,materialStart,materialRefill]);
        Add(materialForm);
        UpdateMaterialControls();
    }
}
